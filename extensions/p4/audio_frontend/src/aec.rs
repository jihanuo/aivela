//! Echo cancellation backends and the policy around them.
//!
//! Two backends exist and they are *not* interchangeable:
//!
//! * [`ReplaySubtractor`] — a deterministic, testable reference canceller: it
//!   finds the bulk delay between what the speaker consumed and what the
//!   microphone hears (normalised cross-correlation of a 40 ms history), then
//!   runs a normalised-LMS FIR aligned at that delay. It is real signal
//!   processing, good enough to validate the pipeline on synthetic replay and
//!   to quantify ERLE / near-end preservation in L1 tests. It is **not** a
//!   production echo canceller: no non-linear processing, no noise
//!   suppression, no comfort noise, a short filter (about 1 ms) and a coarse
//!   double-talk detector. L4 acceptance with real speakers is still open.
//! * [`Unsupported`] — the explicit "no canceller is bound" answer. It never
//!   processes audio: [`Unsupported::process`] always fails and
//!   [`crate::Frontend::start`] refuses with [`crate::Fault::Unsupported`]
//!   instead of passing microphone samples through as if they were clean.
//!
//! The trait object is a clear policy point for the mainline: a WebRTC AEC3
//!   binding plugs in here once its build, licence and provenance review is
//!   done (see `docs/v3/p4/A.md`), without touching the frontend.

/// Which canceller a [`crate::Frontend`] uses.
#[derive(Debug, Clone, PartialEq)]
pub enum AecChoice {
    /// Delay-based reference subtractor.
    ReplaySubtractor {
        /// Largest bulk echo delay tracked (default 240 ms).
        max_delay_ms: u16,
        /// Adaptive FIR length in samples (default 48 ≈ 1 ms at 48 kHz).
        taps: usize,
        /// NLMS step size (default 0.7).
        step: f32,
        /// Skip delay search and start from this delay (it is still tracked).
        initial_delay_ms: Option<u16>,
    },
    /// No canceller bound: `start` refuses, nothing is passed through.
    Unsupported,
}

impl AecChoice {
    pub fn replay_default() -> Self {
        AecChoice::ReplaySubtractor { max_delay_ms: 240, taps: 48, step: 0.7, initial_delay_ms: None }
    }

    pub fn build(&self, proc_rate: u32) -> Box<dyn Canceller> {
        match self {
            AecChoice::ReplaySubtractor { max_delay_ms, taps, step, initial_delay_ms } => {
                Box::new(ReplaySubtractor::new(
                    *max_delay_ms as usize * proc_rate as usize / 1_000,
                    *taps,
                    *step,
                    initial_delay_ms.map(|ms| ms as usize * proc_rate as usize / 1_000),
                ))
            }
            AecChoice::Unsupported => Box::new(Unsupported),
        }
    }

    pub fn name(&self) -> &'static str {
        match self {
            AecChoice::ReplaySubtractor { .. } => "replay-subtractor",
            AecChoice::Unsupported => "unsupported",
        }
    }
}

/// Raised by [`Unsupported`]; the frontend maps it to
/// [`crate::Fault::Unsupported`] and revokes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Unsupported;

/// Per-block diagnostics of the canceller (no audio content).
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct AecReport {
    /// Echo return loss enhancement over this block, centi-dB (only for
    /// echo-dominated blocks that were adapted; 0 otherwise).
    pub erle_cb: i16,
    /// Current bulk delay estimate in processor samples.
    pub delay_samples: Option<usize>,
    /// The filter has adapted on a known delay for enough blocks.
    pub converged: bool,
    /// Near-end speech probably present: adaptation was held.
    pub double_talk: bool,
    /// The reference carried energy in this window.
    pub reference_active: bool,
    /// Correlation between the microphone block and the reference at the
    /// current delay, permille.
    pub correlation_permille: i16,
    /// The filter was adapted in this block.
    pub adapted: bool,
    /// No delay estimate while the reference is active: nothing could be
    /// subtracted from this block.
    pub uncancelled: bool,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct AecStats {
    pub blocks: u64,
    pub adapted_blocks: u64,
    pub held_blocks: u64,
    pub double_talk_blocks: u64,
    pub uncancelled_blocks: u64,
    pub delay_estimates: u64,
    pub delay_changes: u64,
    pub erle_blocks: u64,
    pub sum_erle_cb: i64,
    pub max_erle_cb: i16,
}

impl AecStats {
    pub fn mean_erle_cb(&self) -> f64 {
        if self.erle_blocks == 0 {
            0.0
        } else {
            self.sum_erle_cb as f64 / self.erle_blocks as f64
        }
    }
}

/// One echo canceller. Methods run on the DSP worker only.
pub trait Canceller: Send {
    fn name(&self) -> &'static str;
    /// Largest bulk echo delay, in processor samples.
    fn max_delay_samples(&self) -> usize;
    /// Extra reference history before `max_delay` that the canceller wants
    /// for delay estimation, in processor samples.
    fn reference_history(&self) -> usize;
    fn reset(&mut self);
    /// Process one capture block in place. `reference` covers the monotonic
    /// window that ends at the end of the capture block and starts
    /// `max_delay_samples() + reference_history()` before its start, so its
    /// length is exactly that plus `capture.len()`.
    fn process(&mut self, capture: &mut [f32], reference: &[f32]) -> Result<AecReport, Unsupported>;
    fn stats(&self) -> AecStats;
}

impl Canceller for Unsupported {
    fn name(&self) -> &'static str {
        "unsupported"
    }

    fn max_delay_samples(&self) -> usize {
        0
    }

    fn reference_history(&self) -> usize {
        0
    }

    fn reset(&mut self) {}

    fn process(&mut self, _capture: &mut [f32], _reference: &[f32]) -> Result<AecReport, Unsupported> {
        Err(Unsupported)
    }

    fn stats(&self) -> AecStats {
        AecStats::default()
    }
}

const REF_ACTIVE_RMS: f32 = 1.0e-3; // −60 dBFS
const CAP_ACTIVE_RMS: f32 = 1.0e-4; // −80 dBFS
/// Capture energy above the filter's echo estimate that counts as near-end.
const NEAR_TALK_DB: f32 = 3.0;
/// Capture/reference correlation that says "echo dominated, keep adapting".
const ADAPT_RHO: f32 = 0.60;
const CONVERGE_BLOCKS: u32 = 5;
const COARSE_STEP: usize = 16;
/// Correlation at the current delay below which the lock is considered lost.
const LOST_LOCK_RHO: f32 = 0.50;
/// Consecutive low-correlation blocks (both sides active) before a re-search.
const LOST_LOCK_BLOCKS: u32 = 5;
/// Minimum normalised correlation of a delay peak to be believed.
const MIN_PEAK_RHO: f32 = 0.30;
/// A known delay only moves to a peak at least this strong and this much
/// better than the correlation at the current delay (so double-talk, whose
/// correlation is weak, cannot pull the estimate away).
const CHANGE_PEAK_RHO: f32 = 0.55;
const ESTIMATE_EVERY: u64 = 5;
const MAX_BLOCK: usize = 4_096;

/// Delay-based reference subtractor (NLMS aligned at a tracked bulk delay).
///
/// Per block: (1) energies of the microphone block and the reference window,
/// (2) the capture history is rolled forward, (3) the bulk delay is searched
/// until known and then re-checked every few blocks with hysteresis,
/// (4) an echo estimate from the *current* filter decides double-talk
/// (microphone energy well above the estimate, and not echo-dominated by
/// correlation), (5) the filter runs sample by sample, adapting only when
/// the block is not double-talk.
pub struct ReplaySubtractor {
    max_delay: usize,
    taps: usize,
    mu: f32,
    block: usize,
    history: usize,
    h: Vec<f32>,
    delay: Option<usize>,
    cap_hist: Vec<f32>,
    pre: Vec<f32>,
    y_buf: Vec<f32>,
    adapted_streak: u32,
    low_rho_streak: u32,
    blocks: u64,
    stats: AecStats,
}

impl ReplaySubtractor {
    pub fn new(max_delay: usize, taps: usize, mu: f32, initial_delay: Option<usize>) -> Self {
        let initial = initial_delay.filter(|d| *d <= max_delay);
        ReplaySubtractor {
            max_delay,
            taps: taps.max(2),
            mu: mu.clamp(0.05, 1.0),
            block: 0,
            history: 0,
            h: Vec::new(),
            delay: initial,
            cap_hist: Vec::new(),
            pre: Vec::new(),
            y_buf: Vec::new(),
            adapted_streak: 0,
            low_rho_streak: 0,
            blocks: 0,
            stats: AecStats::default(),
        }
    }

    pub fn delay_samples(&self) -> Option<usize> {
        self.delay
    }

    fn init_for_block(&mut self, block: usize) {
        self.block = block;
        self.history = 4 * block.max(1);
        self.h = vec![0.0; self.taps];
        self.cap_hist = vec![0.0; self.history];
        self.pre = vec![0.0; block];
        self.y_buf = vec![0.0; block];
        self.adapted_streak = 0;
    }

    fn push_history(&mut self) {
        let b = self.block;
        let w = self.history;
        self.cap_hist.copy_within(b..w, 0);
        self.cap_hist[w - b..].copy_from_slice(&self.pre);
    }

    /// Normalised cross-correlation of `a` and the slice of `r` starting at
    /// `base` (every `step` samples).
    fn rho(a: &[f32], r: &[f32], base: usize, step: usize) -> f32 {
        let mut sa = 0.0f32;
        let mut sr = 0.0f32;
        let mut sab = 0.0f32;
        let mut i = 0usize;
        while i < a.len() {
            let j = base + i;
            if j >= r.len() {
                break;
            }
            let x = a[i];
            let y = r[j];
            sa += x * x;
            sr += y * y;
            sab += x * y;
            i += step;
        }
        let denom = (sa * sr).sqrt();
        if denom <= 1e-12 {
            0.0
        } else {
            sab / denom
        }
    }

    /// Best delay for the capture history against the reference window.
    /// `cap_hist[j]` (oldest first, length W) happened at `D + B + j − d` in
    /// the reference window for delay `d`.
    fn search(&self, cap_hist: &[f32], r: &[f32], range: std::ops::Range<usize>, step: usize) -> Option<(usize, f32)> {
        let d_max = self.max_delay;
        let b = self.block;
        let mut best: Option<(usize, f32)> = None;
        let mut d = range.start;
        while d <= range.end.min(d_max) {
            let base = d_max + b;
            if base >= d {
                let rho = Self::rho(cap_hist, r, base - d, step);
                if rho > best.map_or(f32::NEG_INFINITY, |(_, v)| v) {
                    best = Some((d, rho));
                }
            }
            d += step;
        }
        best
    }

    fn estimate_delay(&mut self, r: &[f32]) -> Option<(usize, f32)> {
        let coarse = self.search(&self.cap_hist, r, 0..self.max_delay, COARSE_STEP)?;
        let lo = coarse.0.saturating_sub(COARSE_STEP);
        let fine = self.search(&self.cap_hist, r, lo..coarse.0 + COARSE_STEP, 1)?;
        // Hysteresis: a known delay only moves when the new peak is clearly
        // stronger than the correlation at the current delay.
        if let Some(current) = self.delay {
            let base = self.max_delay + self.block;
            let here = Self::rho(&self.cap_hist, r, base - current, 1);
            // A known delay only moves to a peak that is strong (a real echo
            // route) and clearly better than the correlation where it stands.
            let better = fine.1 >= CHANGE_PEAK_RHO && fine.1 >= here * 1.2;
            if fine.0 != current && !better {
                return Some((current, here));
            }
        }
        // A first estimate needs a real peak.
        if self.delay.is_none() && fine.1 < MIN_PEAK_RHO {
            return None;
        }
        Some(fine)
    }

    /// Echo estimate of sample `n` with the filter as it is now.
    #[inline]
    fn echo_estimate(&self, reference: &[f32], base: isize, n: usize) -> f32 {
        let mut y = 0.0f32;
        for k in 0..self.taps {
            y += self.h[k] * reference[(base + n as isize - k as isize) as usize];
        }
        y
    }
}

impl Canceller for ReplaySubtractor {
    fn name(&self) -> &'static str {
        "replay-subtractor"
    }

    fn max_delay_samples(&self) -> usize {
        self.max_delay
    }

    fn reference_history(&self) -> usize {
        4 * self.block.max(1)
    }

    fn reset(&mut self) {
        self.h.fill(0.0);
        self.cap_hist.fill(0.0);
        self.adapted_streak = 0;
        self.low_rho_streak = 0;
    }

    fn process(&mut self, capture: &mut [f32], reference: &[f32]) -> Result<AecReport, Unsupported> {
        let b = capture.len();
        if b == 0 || b > MAX_BLOCK {
            return Err(Unsupported);
        }
        if b != self.block {
            self.init_for_block(b);
        }
        let d_max = self.max_delay;
        let w = self.history;
        let taps = self.taps;
        if reference.len() != d_max + w + b {
            // The frontend sizes the window from this canceller's own
            // parameters; a mismatch means the caller did not.
            return Err(Unsupported);
        }
        self.blocks += 1;
        self.stats.blocks += 1;
        self.pre.copy_from_slice(capture);

        let e_in: f32 = self.pre.iter().map(|v| v * v).sum();
        let rms_in = (e_in / b as f32).sqrt();
        let ref_energy: f32 = reference.iter().map(|v| v * v).sum();
        let ref_rms = (ref_energy / reference.len() as f32).sqrt();
        let reference_active = ref_rms >= REF_ACTIVE_RMS;
        let capture_active = rms_in >= CAP_ACTIVE_RMS;

        // Correlation at the current delay over this block.
        let mut rho_block = 0.0f32;
        if let Some(d) = self.delay {
            let base = d_max + w;
            if base >= d {
                rho_block = Self::rho(&self.pre, reference, base - d, 1);
            }
        }

        // The capture history is the last four blocks, updated every block so
        // the delay search always sees a contiguous 40 ms window.
        self.push_history();
        // Delay tracking: every block until the delay is known, afterwards only
        // periodically on echo-dominated blocks (the correlation at the current
        // delay is high). Near-end speech must never pull the estimate away.
        let echo_dominated = rho_block >= ADAPT_RHO;
        // A known delay whose correlation stays weak while both sides are
        // active means the route moved (not just near-end speech): after a
        // short streak, search again even if the block is not echo-dominated.
        if self.delay.is_some() && reference_active && capture_active && rho_block < LOST_LOCK_RHO {
            self.low_rho_streak = self.low_rho_streak.saturating_add(1);
        } else {
            self.low_rho_streak = 0;
        }
        let lost_lock = self.low_rho_streak >= LOST_LOCK_BLOCKS;
        if reference_active && capture_active && (self.delay.is_none() || ((echo_dominated || lost_lock) && self.blocks % ESTIMATE_EVERY == 0)) {
            self.low_rho_streak = 0;
            if let Some((d, _)) = self.estimate_delay(reference) {
                self.stats.delay_estimates += 1;
                match self.delay {
                    None => {
                        self.delay = Some(d);
                        self.adapted_streak = 0;
                        self.h.fill(0.0);
                    }
                    Some(current) if d != current => {
                        self.stats.delay_changes += 1;
                        if d.abs_diff(current) > taps / 2 {
                            self.h.fill(0.0);
                            self.adapted_streak = 0;
                        }
                        self.delay = Some(d);
                    }
                    _ => {}
                }
            }
        }

        // The adaptive window is centred on the bulk delay: it spans `lead`
        // samples after the estimate and the rest before it, so a ±taps/2
        // error in the bulk estimate (common with low-passed signals, whose
        // correlation peak is broad) is absorbed by the filter instead of
        // leaving an unmodellable residual.
        let lead = match self.delay {
            Some(d) => (taps / 2).min(d),
            None => 0,
        };
        let aligned = match self.delay {
            Some(d) => (d_max + w) as isize - d as isize + lead as isize >= taps as isize - 1,
            None => false,
        };

        // Pass 1: echo estimate with the filter as it stands, for the
        // double-talk statistic.
        let mut e_y = 0.0f32;
        if aligned {
            let base = (d_max + w) as isize - self.delay.unwrap() as isize + lead as isize;
            for n in 0..b {
                let y = self.echo_estimate(reference, base, n);
                self.y_buf[n] = y;
                e_y += y * y;
            }
        } else {
            self.y_buf[..b].fill(0.0);
        }
        let near_db = if e_y > 1.0e-12 { 10.0 * (e_in / e_y).log10() } else { f32::INFINITY };
        let both_active = capture_active && reference_active;
        let double_talk = aligned && both_active && near_db >= NEAR_TALK_DB && rho_block < ADAPT_RHO;
        let adapt = aligned && both_active && !double_talk;
        let uncancelled = both_active && self.delay.is_none();

        // Pass 2: subtract, adapting sample by sample when allowed.
        let mut e_out = 0.0f32;
        if aligned {
            let base = (d_max + w) as isize - self.delay.unwrap() as isize + lead as isize;
            for n in 0..b {
                let e = if adapt {
                    let y = self.echo_estimate(reference, base, n);
                    self.pre[n] - y
                } else {
                    self.pre[n] - self.y_buf[n]
                };
                capture[n] = e;
                e_out += e * e;
                if adapt {
                    let mut norm = 0.0f32;
                    for k in 0..taps {
                        let u = reference[(base + n as isize - k as isize) as usize];
                        norm += u * u;
                    }
                    let g = self.mu * e / (norm + 1.0e-6);
                    for k in 0..taps {
                        self.h[k] += g * reference[(base + n as isize - k as isize) as usize];
                    }
                }
            }
        } else {
            // Nothing to subtract: the block is left unchanged and the
            // report says so (`uncancelled` when the reference is active).
            e_out = e_in;
        }

        if adapt {
            self.stats.adapted_blocks += 1;
            self.adapted_streak = self.adapted_streak.saturating_add(1);
        } else if aligned && both_active {
            self.stats.held_blocks += 1;
            if double_talk {
                self.stats.double_talk_blocks += 1;
            }
        }
        if uncancelled {
            self.stats.uncancelled_blocks += 1;
        }
        let converged = aligned && self.adapted_streak >= CONVERGE_BLOCKS;
        let mut erle_cb = 0i16;
        if adapt && e_in > 1.0e-10 && e_out > 0.0 {
            let db = 10.0 * (e_in / e_out).log10();
            erle_cb = (db * 100.0).round().clamp(0.0, 9_999.0) as i16;
            self.stats.erle_blocks += 1;
            self.stats.sum_erle_cb += erle_cb as i64;
            self.stats.max_erle_cb = self.stats.max_erle_cb.max(erle_cb);
        }
        Ok(AecReport {
            erle_cb,
            delay_samples: self.delay,
            converged,
            double_talk,
            reference_active,
            correlation_permille: (rho_block * 1_000.0).round().clamp(-1000.0, 1000.0) as i16,
            adapted: adapt,
            uncancelled,
        })
    }

    fn stats(&self) -> AecStats {
        self.stats
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Deterministic band-limited noise (LCG + one-pole low-pass).
    fn noise(n: usize, seed: u64) -> Vec<f32> {
        let mut state = seed;
        let mut lp = 0.0f32;
        (0..n)
            .map(|_| {
                state = state.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
                let x = ((state >> 33) as f32 / (1u64 << 31) as f32) * 2.0 - 1.0;
                lp = lp * 0.6 + x * 0.4;
                lp
            })
            .collect()
    }

    const RATE: usize = 48_000;
    const B: usize = 480;

    /// Synthetic room: the microphone hears `near + 0.5·far(t − delay)` plus
    /// two late reflections.
    fn room(far: &[f32], near: &[f32], delay: usize) -> Vec<f32> {
        (0..far.len())
            .map(|i| {
                let at = |k: usize| if i >= k { far[i - k] } else { 0.0 };
                near[i] + 0.5 * at(delay) + 0.3 * at(delay + 7) + 0.15 * at(delay + 19)
            })
            .collect()
    }

    /// Feed `mic` through the canceller in 10 ms blocks with the reference
    /// window the frontend would supply (the window is zero where the
    /// stream has not started yet).
    fn run(far: &[f32], mic: &[f32], aec: &mut ReplaySubtractor) -> (Vec<f32>, Vec<AecReport>) {
        let d_max = aec.max_delay_samples();
        let w = 4 * B;
        let n = mic.len();
        let mut out = Vec::with_capacity(n);
        let mut reports = Vec::new();
        let mut pos = 0;
        while pos + B <= n {
            let block_end = pos + B;
            let from = block_end.saturating_sub(d_max + w);
            let mut reference = vec![0.0; d_max + w + B];
            let offset = d_max + w + B - (block_end - from);
            reference[offset..].copy_from_slice(&far[from..block_end]);
            let mut block = mic[pos..block_end].to_vec();
            let report = aec.process(&mut block, &reference).unwrap();
            out.extend_from_slice(&block);
            reports.push(report);
            pos = block_end;
        }
        (out, reports)
    }

    fn rms(s: &[f32]) -> f32 {
        (s.iter().map(|v| v * v).sum::<f32>() / s.len().max(1) as f32).sqrt()
    }

    fn db(x: f32) -> f32 {
        20.0 * x.max(1e-9).log10()
    }

    fn ms(x: usize) -> usize {
        x * RATE / 1_000
    }

    #[test]
    fn far_only_is_suppressed_after_convergence() {
        let delay = ms(60);
        let mut aec = ReplaySubtractor::new(ms(240), 48, 0.7, None);
        let far = noise(RATE, 7);
        let near = vec![0.0; RATE];
        let mic = room(&far, &near, delay);
        let (out, reports) = run(&far, &mic, &mut aec);
        assert!(reports[29].converged, "converged by 300 ms");
        assert!(aec.delay_samples().is_some_and(|d| d.abs_diff(delay) <= 2), "bulk delay found near {delay}");
        assert!(reports[30..].iter().all(|r| r.adapted && !r.double_talk), "keeps adapting on far-only");
        let warm = ms(300);
        let erle = db(rms(&mic[warm..])) - db(rms(&out[warm..]));
        assert!(erle >= 20.0, "ERLE {erle:.1} dB (mic {} dB, residue {} dB)", db(rms(&mic[warm..])), db(rms(&out[warm..])));
        assert_eq!(aec.stats().uncancelled_blocks, 0, "delay found on the first active block");
        assert!(aec.stats().mean_erle_cb() >= 2_000.0, "mean ERLE {:.1} dB", aec.stats().mean_erle_cb() / 100.0);
    }

    #[test]
    fn near_only_passes_unchanged() {
        let mut aec = ReplaySubtractor::new(ms(240), 48, 0.7, None);
        let far = vec![0.0; RATE];
        let near = noise(RATE, 11);
        let mic = room(&far, &near, 0);
        let (out, reports) = run(&far, &mic, &mut aec);
        assert!(reports.iter().all(|r| !r.reference_active && !r.adapted && !r.uncancelled));
        let max_diff = out.iter().zip(&mic).map(|(a, b)| (a - b).abs()).fold(0.0, f32::max);
        assert_eq!(max_diff, 0.0, "bit-exact when the reference is silent");
        assert_eq!(aec.delay_samples(), None);
    }

    #[test]
    fn double_talk_keeps_near_end_and_cuts_echo() {
        let delay = ms(60);
        let mut aec = ReplaySubtractor::new(ms(240), 48, 0.7, None);
        let far = noise(2 * RATE, 5);
        // Near-end speech starts at 400 ms, about 10 dB above the echo.
        let mut near = vec![0.0; ms(400)];
        near.extend(noise(2 * RATE - ms(400), 13).into_iter().map(|v| 1.58 * v));
        let mic = room(&far, &near, delay);
        let (out, reports) = run(&far, &mic, &mut aec);
        // Far-only region: converged and suppressed.
        let a = ms(200)..ms(400);
        let erle_a = db(rms(&mic[a.clone()])) - db(rms(&out[a.clone()]));
        assert!(erle_a >= 20.0, "far-only ERLE {erle_a:.1} dB");
        // Double-talk region: the near-end survives and the echo is reduced.
        let b = ms(500)..2 * RATE;
        let near_rms = rms(&near[b.clone()]);
        let out_rms = rms(&out[b.clone()]);
        let echo_err_out: f32 = out[b.clone()].iter().zip(&near[b.clone()]).map(|(o, n)| (o - n) * (o - n)).sum();
        let echo_err_in: f32 = mic[b.clone()].iter().zip(&near[b.clone()]).map(|(o, n)| (o - n) * (o - n)).sum();
        let echo_cut_db = 10.0 * (echo_err_in / echo_err_out.max(1e-12)).log10();
        assert!(db(out_rms) > db(near_rms) - 2.0, "near-end retained: out {} vs near {} dB", db(out_rms), db(near_rms));
        assert!(db(out_rms) < db(near_rms) + 1.5, "no gain on the near-end: out {} vs near {} dB", db(out_rms), db(near_rms));
        assert!(echo_cut_db >= 6.0, "echo reduced by {echo_cut_db:.1} dB during double-talk");
        assert!(aec.stats().double_talk_blocks > 0, "adaptation held during double-talk: {:?}", aec.stats());
        assert!(reports[ms(500) / B..].iter().any(|r| r.double_talk));
    }

    #[test]
    fn tracks_a_delay_change() {
        let mut aec = ReplaySubtractor::new(ms(240), 48, 0.7, None);
        let far = noise(RATE, 3);
        let near = vec![0.0; RATE];
        let first = room(&far[..ms(500)], &near[..ms(500)], ms(60));
        let mut far2 = far.clone();
        far2[..ms(60)].fill(0.0);
        let second = room(&far2[ms(500)..], &near[ms(500)..], ms(150));
        let mut mic = first;
        mic.extend(second);
        let (_, reports) = run(&far, &mic, &mut aec);
        assert_eq!(aec.stats().delay_changes, 1, "exactly one route change");
        assert_eq!(aec.delay_samples(), Some(ms(150)));
        assert!(reports.last().unwrap().converged, "re-converged after the change");
        assert!(reports[95..].iter().all(|r| r.adapted));
    }

    #[test]
    fn unsupported_refuses_instead_of_passing_through() {
        let mut aec = Unsupported;
        let mut block = [0.5f32; 480];
        assert_eq!(aec.process(&mut block, &[0.0; 480]), Err(Unsupported));
        assert_eq!(aec.name(), "unsupported");
        assert_eq!(AecChoice::Unsupported.name(), "unsupported");
        assert!(AecChoice::Unsupported.build(48_000).process(&mut block, &[]).is_err());
    }

    #[test]
    fn reset_forgets_the_path() {
        let far = noise(RATE, 3);
        let near = vec![0.0; RATE];
        let mut aec = ReplaySubtractor::new(ms(240), 48, 0.7, None);
        let (_, reports) = run(&far, &room(&far, &near, ms(60)), &mut aec);
        assert!(reports.last().unwrap().converged);
        aec.reset();
        assert!(aec.h.iter().all(|h| *h == 0.0));
        assert!(aec.cap_hist.iter().all(|h| *h == 0.0));
        assert_eq!(aec.adapted_streak, 0);
    }

    #[test]
    fn initial_delay_shortcuts_the_search() {
        let far = noise(RATE, 3);
        let near = vec![0.0; RATE];
        let mut aec = ReplaySubtractor::new(ms(240), 48, 0.7, Some(ms(60)));
        assert_eq!(aec.delay_samples(), Some(ms(60)));
        let (out, _) = run(&far, &room(&far, &near, ms(60)), &mut aec);
        let warm = ms(300);
        assert!(db(rms(&room(&far, &near, ms(60))[warm..])) - db(rms(&out[warm..])) >= 20.0);
        // A hint beyond the tracked range is ignored.
        let aec = ReplaySubtractor::new(ms(240), 48, 0.7, Some(ms(300)));
        assert_eq!(aec.delay_samples(), None);
    }
}
