//! Rational windowed-sinc resampler with phase continuity across packets.
//!
//! The frontend resamples twice: device rate → processor rate (so the echo
//! canceller works on exact 10 ms blocks) and processor rate → 24 kHz (the
//! brain's PCM16 format). Both stages must be *phase continuous*: the
//! fractional position and the last `taps − 1` input samples survive between
//! calls, so feeding a stream in unequal-sized buffers yields exactly the same
//! samples as feeding it in one buffer. The filter is the same object on the
//! microphone and the speaker path, so its group delay cancels in the
//! alignment.
//!
//! Design: polyphase decomposition of a Blackman-windowed sinc low-pass at
//! the lower of the two Nyquist frequencies (rolloff 0.945), 24 taps per
//! phase, each phase normalised to unity DC gain. Upsampling factor `P =
//! out/gcd`, downsampling factor `Q = in/gcd` (160/147 for 44.1 → 48 kHz,
//! 80/147 for 44.1 → 24 kHz, 1/2 for 48 → 24 kHz). Equal rates pass through
//! bit-exactly.

const TAPS: usize = 24;
const ROLLOFF: f64 = 0.945;

#[derive(Debug, Clone)]
pub struct SincResampler {
    in_rate: u32,
    out_rate: u32,
    up: u32,
    down: u32,
    table: Vec<f32>,
    history: Vec<f32>,
    /// Integer part of the next output position, counted in input samples
    /// since the last call (index into `history ++ input`).
    n: usize,
    /// Fractional phase of the next output position in `[0, up)`.
    phase: u32,
    in_count: u64,
    out_count: u64,
}

fn gcd(mut a: u64, mut b: u64) -> u64 {
    while b != 0 {
        let t = a % b;
        a = b;
        b = t;
    }
    a
}

impl SincResampler {
    pub fn new(in_rate: u32, out_rate: u32) -> Self {
        assert!(in_rate > 0 && out_rate > 0, "sample rates must be positive");
        let g = gcd(in_rate as u64, out_rate as u64) as u32;
        let up = out_rate / g;
        let down = in_rate / g;
        let identity = in_rate == out_rate;
        let table = if identity { Vec::new() } else { build_table(up, down) };
        let history_len = if identity { 0 } else { TAPS - 1 };
        SincResampler {
            in_rate,
            out_rate,
            up,
            down,
            table,
            history: vec![0.0; history_len],
            // The first output is aligned with the first input sample: the
            // position counter indexes `history ++ input`, so it starts after
            // the zero history.
            n: history_len,
            phase: 0,
            in_count: 0,
            out_count: 0,
        }
    }

    pub fn in_rate(&self) -> u32 {
        self.in_rate
    }

    pub fn out_rate(&self) -> u32 {
        self.out_rate
    }

    pub fn is_identity(&self) -> bool {
        self.in_rate == self.out_rate
    }

    /// Group delay in input samples (the symmetric filter's centre).
    pub fn latency_input_samples(&self) -> f64 {
        if self.is_identity() {
            0.0
        } else {
            (TAPS * self.up as usize - 1) as f64 / (2.0 * self.up as f64)
        }
    }

    /// Output samples produced after `total_in` input samples (closed form).
    pub fn expected_output(&self, total_in: u64) -> u64 {
        if self.is_identity() {
            total_in
        } else {
            ((total_in * self.up as u64) + self.down as u64 - 1) / self.down as u64
        }
    }

    pub fn in_count(&self) -> u64 {
        self.in_count
    }

    pub fn out_count(&self) -> u64 {
        self.out_count
    }

    /// Forget the phase and history so audio from before a stop cannot leak
    /// into the next stream. The next output is aligned with the first input
    /// sample (the `taps − 1` samples before it are treated as silence).
    pub fn reset(&mut self) {
        self.history.iter_mut().for_each(|v| *v = 0.0);
        self.n = self.history.len();
        self.phase = 0;
        self.in_count = 0;
        self.out_count = 0;
    }

    /// Feed interleaved-free mono input; append output samples to `out`.
    pub fn push(&mut self, input: &[f32], out: &mut Vec<f32>) {
        if input.is_empty() {
            return;
        }
        if self.is_identity() {
            out.extend_from_slice(input);
            self.in_count += input.len() as u64;
            self.out_count += input.len() as u64;
            return;
        }
        let hist_len = self.history.len();
        let total = hist_len + input.len();
        debug_assert!(self.n >= hist_len.min(total), "resampler position re-based incorrectly");
        let up = self.up as usize;
        let sample_at = |idx: isize| -> f32 {
            if idx < 0 {
                0.0
            } else {
                let idx = idx as usize;
                if idx < hist_len {
                    self.history[idx]
                } else {
                    input[idx - hist_len]
                }
            }
        };
        while self.n < total {
            let n = self.n as isize;
            let base = self.phase as usize;
            let mut acc = 0.0f32;
            let mut k = 0usize;
            while k < TAPS {
                acc += self.table[base + k * up] * sample_at(n - k as isize);
                k += 1;
            }
            out.push(acc);
            self.out_count += 1;
            self.phase += self.down;
            while self.phase >= self.up {
                self.phase -= self.up;
                self.n += 1;
            }
        }
        // Keep the last `hist_len` samples of `history ++ input`.
        if input.len() >= hist_len {
            let start = input.len() - hist_len;
            self.history.copy_from_slice(&input[start..]);
        } else {
            self.history.copy_within(input.len()..hist_len, 0);
            self.history[hist_len - input.len()..].copy_from_slice(input);
        }
        // The next output position is re-based on the new history: the first
        // `input.len()` samples of `history ++ input` are gone.
        self.n -= input.len();
        self.in_count += input.len() as u64;
    }
}

fn build_table(up: u32, down: u32) -> Vec<f32> {
    let up = up as usize;
    let len = TAPS * up;
    // Cutoff at the lower Nyquist, in cycles per sample at the upsampled rate.
    let cutoff = 0.5 * (1.0 / up as f64).min(1.0 / down as f64) * ROLLOFF;
    let centre = (len - 1) as f64 / 2.0;
    let mut table = vec![0.0f32; len];
    for i in 0..len {
        let x = i as f64 - centre;
        let sinc = if x.abs() < 1e-9 { 1.0 } else { (2.0 * std::f64::consts::PI * cutoff * x).sin() / (2.0 * std::f64::consts::PI * cutoff * x) };
        let t = i as f64 / (len - 1) as f64;
        let blackman = 0.42 - 0.5 * (2.0 * std::f64::consts::PI * t).cos() + 0.08 * (4.0 * std::f64::consts::PI * t).cos();
        table[i] = (up as f64 * 2.0 * cutoff * sinc * blackman) as f32;
    }
    // Normalise every phase to unity DC gain.
    for phase in 0..up {
        let sum: f32 = (0..TAPS).map(|k| table[phase + k * up]).sum();
        if sum.abs() > 1e-9 {
            for k in 0..TAPS {
                table[phase + k * up] /= sum;
            }
        }
    }
    table
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sine(rate: u32, freq: f64, n: usize) -> Vec<f32> {
        (0..n).map(|i| (2.0 * std::f64::consts::PI * freq * i as f64 / rate as f64).sin() as f32).collect()
    }

    #[test]
    fn output_count_matches_closed_form_for_44100_and_48000() {
        for (a, b) in [(44_100u32, 48_000u32), (48_000, 24_000), (44_100, 24_000), (16_000, 48_000), (48_000, 48_000)] {
            let mut r = SincResampler::new(a, b);
            let input = sine(a, 440.0, a as usize * 3);
            let mut out = Vec::new();
            r.push(&input, &mut out);
            assert_eq!(out.len() as u64, r.expected_output(input.len() as u64), "{a}->{b}");
            let expected = (input.len() as f64 * b as f64 / a as f64).round() as i64;
            assert!((out.len() as i64 - expected).abs() <= 1, "{a}->{b}: {} vs {expected}", out.len());
        }
    }

    #[test]
    fn chunking_does_not_change_the_output() {
        let input = sine(44_100, 1_000.0, 4_410 * 4);
        for (a, b) in [(44_100u32, 48_000u32), (48_000, 24_000), (44_100, 24_000)] {
            let mut whole = SincResampler::new(a, b);
            let mut expected = Vec::new();
            whole.push(&input, &mut expected);
            for split in [1usize, 7, 441, 999, 4_409] {
                let mut parts = SincResampler::new(a, b);
                let mut actual = Vec::new();
                let mut pos = 0;
                while pos < input.len() {
                    let step = split.min(input.len() - pos);
                    parts.push(&input[pos..pos + step], &mut actual);
                    pos += step;
                }
                assert_eq!(actual.len(), expected.len(), "{a}->{b} split {split}");
                assert!(actual.iter().zip(&expected).all(|(x, y)| (x - y).abs() < 1e-5), "{a}->{b} split {split}");
            }
        }
    }

    #[test]
    fn preserves_a_tone_and_attenuates_above_nyquist() {
        // 44.1k -> 24k: 1 kHz passes, 20 kHz must be strongly suppressed.
        let mut r = SincResampler::new(44_100, 24_000);
        let mut out = Vec::new();
        r.push(&sine(44_100, 1_000.0, 44_100), &mut out);
        let body = &out[2_000..out.len() - 2_000];
        let rms = |s: &[f32]| (s.iter().map(|v| v * v).sum::<f32>() / s.len() as f32).sqrt();
        assert!((rms(body) - std::f32::consts::FRAC_1_SQRT_2).abs() < 0.01, "{}", rms(body));
        let mut r2 = SincResampler::new(44_100, 24_000);
        let mut out2 = Vec::new();
        r2.push(&sine(44_100, 20_000.0, 44_100), &mut out2);
        let body2 = &out2[2_000..out2.len() - 2_000];
        assert!(rms(body2) < 0.01, "alias suppressed: {}", rms(body2));
    }

    #[test]
    fn identity_is_bit_exact_and_reset_clears_state() {
        let mut r = SincResampler::new(48_000, 48_000);
        let mut out = Vec::new();
        r.push(&[0.25, -0.5, 0.75], &mut out);
        assert_eq!(out, vec![0.25, -0.5, 0.75]);
        assert_eq!(r.latency_input_samples(), 0.0);
        let mut d = SincResampler::new(48_000, 24_000);
        let mut first = Vec::new();
        d.push(&sine(48_000, 500.0, 960), &mut first);
        d.reset();
        let mut again = Vec::new();
        d.push(&sine(48_000, 500.0, 960), &mut again);
        assert_eq!(first, again);
        assert_eq!(d.in_count(), 960);
    }

    #[test]
    fn long_stream_has_no_cumulative_error() {
        let mut r = SincResampler::new(44_100, 48_000);
        let block = sine(44_100, 300.0, 441);
        let mut total = 0u64;
        for _ in 0..10_000 {
            let mut out = Vec::new();
            r.push(&block, &mut out);
            total += out.len() as u64;
        }
        // 10 000 × 441 = 4 410 000 input samples = 4 800 000 output samples exactly.
        assert_eq!(r.in_count(), 4_410_000);
        assert_eq!(total, 4_800_000);
    }
}
