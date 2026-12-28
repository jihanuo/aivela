//! Playback reference ring.
//!
//! Stores what the speaker actually consumed, resampled to the processor
//! rate, indexed by the *render* timeline, together with the clock that maps
//! that timeline onto monotonic time. The echo canceller asks for the
//! reference covering a monotonic window that ends at the end of a microphone
//! block and starts `max_delay` before its start; the ring answers with the
//! samples and a [`Coverage`] verdict.
//!
//! Two states are kept apart on purpose:
//!
//! * **known silence** — nothing was played (host output idle, mute, stop,
//!   underrun) and the ring holds explicit zeros for that interval. Frames
//!   stay trusted; the canceller simply sees a zero far-end.
//! * **reference lost** — the interval is outside what the ring knows (the
//!   render stream stalled, the device changed, a block was dropped or the
//!   history was evicted). The frontend must revoke: it cannot tell whether
//!   the microphone hears the assistant at that moment.
//!
//! A hole in the render positions is reported to the caller, which either
//! fills it with known silence (policy) or revokes.

use crate::clock::{BlockStamp, ClockInfo, ClockLimits, SampleClock};

/// Circular buffer of processor-rate render samples.
#[derive(Debug, Clone)]
pub struct ReferenceRing {
    capacity: usize,
    buf: Vec<f32>,
    head: usize,
    /// Logical first sample held (render timeline index).
    start: u64,
    /// Valid samples held.
    len: usize,
    clock: SampleClock,
    stats: ReferenceStats,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct ReferenceStats {
    pub data_blocks: u64,
    pub silence_blocks: u64,
    pub data_samples: u64,
    pub silence_samples: u64,
    pub evicted_samples: u64,
    pub windows: u64,
    pub windows_full: u64,
    pub windows_missing_samples: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Coverage {
    Full,
    /// Part of the requested window lies outside the known range; the
    /// missing samples are zero in the output.
    Partial { missing: u64 },
    Missing,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PushReport {
    pub clock: ClockInfo,
    pub evicted: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RingError {
    /// The block starts after the end of the known range; the caller fills
    /// the hole with [`ReferenceRing::push_silence`] or revokes.
    Gap { expected: u64, got: u64, missing: u64 },
    /// The block re-winds the render timeline.
    Rewind { expected: u64, got: u64 },
    /// The render clock rejected the block (skew, drift, empty).
    Clock(&'static str),
}

impl ReferenceRing {
    pub fn new(capacity_samples: usize, proc_rate: u32) -> Self {
        let capacity = capacity_samples.max(2);
        ReferenceRing {
            capacity,
            buf: vec![0.0; capacity],
            head: 0,
            start: 0,
            len: 0,
            clock: SampleClock::new(proc_rate, ClockLimits::default()),
            stats: ReferenceStats::default(),
        }
    }

    pub fn with_clock_limits(mut self, limits: ClockLimits) -> Self {
        self.clock = SampleClock::new(self.clock.rate(), limits);
        self
    }

    pub fn reset(&mut self) {
        self.head = 0;
        self.start = 0;
        self.len = 0;
        self.clock.reset();
        self.stats = ReferenceStats::default();
    }

    pub fn capacity(&self) -> usize {
        self.capacity
    }

    pub fn len(&self) -> usize {
        self.len
    }

    pub fn is_empty(&self) -> bool {
        self.len == 0
    }

    /// Known render-timeline range `[first, end)` (processor-rate indices).
    pub fn known_range(&self) -> Option<(u64, u64)> {
        (self.len > 0).then(|| (self.start, self.start + self.len as u64))
    }

    /// Monotonic window currently known: `[first_t, end_t)`.
    pub fn known_t_range(&self) -> Option<(u64, u64)> {
        let (first, end) = self.known_range()?;
        Some((self.clock.t_ns_of(first)?, self.clock.t_ns_of(end)?))
    }

    /// Monotonic instant of the newest known sample (exclusive end).
    pub fn latest_t_ns(&self) -> Option<u64> {
        let (_, end) = self.known_range()?;
        self.clock.t_ns_of(end)
    }

    pub fn stats(&self) -> &ReferenceStats {
        &self.stats
    }

    pub fn clock(&self) -> &SampleClock {
        &self.clock
    }

    /// Append contiguous render samples. `first_sample` is the first sample's
    /// index on the render timeline and `t_ns` its monotonic instant. When the
    /// block starts after the end of the known range the push is refused with
    /// [`RingError::Gap`] and nothing is anchored: the caller either fills the
    /// hole with known silence and pushes again, or revokes.
    pub fn push(
        &mut self,
        first_sample: u64,
        t_ns: u64,
        samples: &[f32],
        known_silence: bool,
    ) -> Result<PushReport, RingError> {
        if samples.is_empty() {
            return Err(RingError::Clock("empty render block"));
        }
        if let Some((_, known_end)) = self.known_range() {
            if first_sample > known_end {
                return Err(RingError::Gap { expected: known_end, got: first_sample, missing: first_sample - known_end });
            }
            if first_sample < known_end {
                return Err(RingError::Rewind { expected: known_end, got: first_sample });
            }
        }
        let stamp = BlockStamp { first_sample, t_ns, len: samples.len() as u32 };
        let clock = self.clock.check(stamp).map_err(|_| RingError::Clock("render clock rejected block"))?.0;
        let evicted = self.write(first_sample, samples, known_silence);
        Ok(PushReport { clock, evicted })
    }

    /// Explicit known silence for `[first_sample, first_sample + len)` on the
    /// render timeline. Used for holes and for intervals the host knows it
    /// produced no sound for.
    pub fn push_silence(&mut self, first_sample: u64, t_ns: u64, len: usize) -> Result<PushReport, RingError> {
        if len == 0 || len > 1 << 20 {
            return Err(RingError::Clock("silence length out of range"));
        }
        if let Some((_, known_end)) = self.known_range() {
            if first_sample != known_end {
                return Err(RingError::Gap { expected: known_end, got: first_sample, missing: 0 });
            }
        }
        let stamp = BlockStamp { first_sample, t_ns, len: len as u32 };
        let clock = self.clock.check(stamp).map_err(|_| RingError::Clock("render clock rejected silence"))?.0;
        let zeros = vec![0.0; len];
        let evicted = self.write(first_sample, &zeros, true);
        Ok(PushReport { clock, evicted })
    }

    fn write(&mut self, first_sample: u64, samples: &[f32], known_silence: bool) -> u64 {
        let n = samples.len().min(self.capacity);
        let samples = &samples[samples.len() - n..];
        if self.len == 0 {
            self.start = first_sample;
            self.head = 0;
        }
        let mut evicted = 0usize;
        if self.len + n > self.capacity {
            evicted = self.len + n - self.capacity;
            self.head = (self.head + evicted) % self.capacity;
            self.start += evicted as u64;
            self.len -= evicted;
            self.stats.evicted_samples += evicted as u64;
        }
        for (j, &s) in samples.iter().enumerate() {
            self.buf[(self.head + self.len + j) % self.capacity] = s;
        }
        self.len += n;
        if known_silence {
            self.stats.silence_blocks += 1;
            self.stats.silence_samples += n as u64;
        } else {
            self.stats.data_blocks += 1;
            self.stats.data_samples += n as u64;
        }
        evicted as u64
    }

    /// Copy the reference for the monotonic window `[from_t, to_t)` into
    /// `out` (its length is the window size in processor samples). Samples
    /// outside the known range are set to zero and counted as missing.
    pub fn window(&mut self, from_t: u64, to_t: u64, out: &mut [f32]) -> Coverage {
        self.stats.windows += 1;
        let Some(from_idx) = self.clock.sample_at(from_t) else {
            self.stats.windows_missing_samples += out.len() as u64;
            out.fill(0.0);
            return Coverage::Missing;
        };
        let _ = to_t;
        let from_idx = from_idx.round() as i64;
        let (lo, hi) = match self.known_range() {
            Some((a, b)) => (a as i64, b as i64),
            None => {
                self.stats.windows_missing_samples += out.len() as u64;
                out.fill(0.0);
                return Coverage::Missing;
            }
        };
        let first = from_idx;
        let last = from_idx + out.len() as i64;
        if first >= lo && last <= hi {
            let logical = (first - self.start as i64) as usize;
            let begin = (self.head + logical) % self.capacity;
            let n = out.len();
            if begin + n <= self.capacity {
                out.copy_from_slice(&self.buf[begin..begin + n]);
            } else {
                let tail = self.capacity - begin;
                out[..tail].copy_from_slice(&self.buf[begin..]);
                out[tail..].copy_from_slice(&self.buf[..n - tail]);
            }
            self.stats.windows_full += 1;
            return Coverage::Full;
        }
        let mut missing = 0u64;
        for (i, o) in out.iter_mut().enumerate() {
            let idx = first + i as i64;
            if idx >= lo && idx < hi {
                let logical = (idx - self.start as i64) as usize;
                *o = self.buf[(self.head + logical) % self.capacity];
            } else {
                *o = 0.0;
                missing += 1;
            }
        }
        self.stats.windows_missing_samples += missing;
        if missing == 0 {
            Coverage::Full
        } else if missing >= out.len() as u64 {
            Coverage::Missing
        } else {
            Coverage::Partial { missing }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ms(x: u64) -> u64 {
        x * 1_000_000
    }

    #[test]
    fn push_and_read_back_full_window() {
        let mut r = ReferenceRing::new(960, 48_000);
        let data: Vec<f32> = (0..480).map(|i| i as f32 / 480.0).collect();
        let rep = r.push(0, ms(10), &data, false).unwrap();
        assert_eq!(rep.evicted, 0);
        assert_eq!(r.known_range(), Some((0, 480)));
        assert_eq!(r.known_t_range(), Some((ms(10), ms(20))));
        let mut out = vec![0.0; 480];
        assert_eq!(r.window(ms(10), ms(20), &mut out), Coverage::Full);
        assert_eq!(out, data);
        let mut early = vec![7.0; 480];
        assert_eq!(r.window(ms(0), ms(10), &mut early), Coverage::Missing);
        assert!(early.iter().all(|&v| v == 0.0));
        let mut straddle = vec![7.0; 960];
        assert_eq!(r.window(ms(0), ms(20), &mut straddle), Coverage::Partial { missing: 480 });
        assert_eq!(&straddle[480..], &data[..]);
        assert_eq!(r.stats().windows, 3);
        assert_eq!(r.stats().windows_full, 1);
        assert_eq!(r.stats().windows_missing_samples, 960);
    }

    #[test]
    fn wraps_and_evicts_oldest() {
        let mut r = ReferenceRing::new(1_000, 48_000);
        let a: Vec<f32> = (0..600).map(|i| i as f32).collect();
        let b: Vec<f32> = (600..1_200).map(|i| i as f32).collect();
        assert_eq!(r.push(0, 0, &a, false).unwrap().evicted, 0);
        let rep = r.push(600, r.clock().t_ns_of(600).unwrap(), &b, false).unwrap();
        assert_eq!(rep.evicted, 200);
        assert_eq!(r.known_range(), Some((200, 1_200)));
        assert_eq!(r.stats().evicted_samples, 200);
        let t200 = r.clock().t_ns_of(200).unwrap();
        let t1200 = r.clock().t_ns_of(1_200).unwrap();
        let mut out = vec![0.0; 1_000];
        assert_eq!(r.window(t200, t1200, &mut out), Coverage::Full);
        assert_eq!(out, (200..1_200).map(|i| i as f32).collect::<Vec<_>>());
        assert_eq!(r.stats().windows_full, 1);
        assert_eq!(r.stats().windows, 1);
    }

    #[test]
    fn gaps_are_refused_until_filled_and_rewind_is_rejected() {
        let mut r = ReferenceRing::new(4_800, 48_000);
        r.push(0, 0, &vec![0.5; 480], false).unwrap();
        let err = r.push(960, ms(20), &vec![0.25; 480], false).unwrap_err();
        assert_eq!(err, RingError::Gap { expected: 480, got: 960, missing: 480 });
        assert_eq!(r.known_range(), Some((0, 480)), "refused push stored nothing");
        // Fill policy: known silence for the hole, then the block lands.
        let t480 = r.clock().t_ns_of(480).unwrap();
        r.push_silence(480, t480, 480).unwrap();
        r.push(960, r.clock().t_ns_of(960).unwrap(), &vec![0.25; 480], false).unwrap();
        assert_eq!(r.known_range(), Some((0, 1_440)));
        let mut out = vec![9.0; 1_440];
        assert_eq!(r.window(0, ms(30), &mut out), Coverage::Full);
        assert!(out[480..960].iter().all(|&v| v == 0.0));
        assert!(out[960..].iter().all(|&v| v == 0.25));
        assert_eq!(r.stats().silence_blocks, 1);
        assert_eq!(r.stats().silence_samples, 480);
        assert!(matches!(r.push(1_000, ms(30), &vec![0.5; 10], false), Err(RingError::Rewind { .. })));
        // Silence must also be contiguous.
        assert!(matches!(r.push_silence(2_000, ms(40), 10), Err(RingError::Gap { .. })));
    }

    #[test]
    fn known_silence_is_data_not_a_hole() {
        let mut r = ReferenceRing::new(4_800, 48_000);
        r.push(0, 0, &vec![0.5; 480], false).unwrap();
        r.push_silence(480, ms(10), 480).unwrap();
        assert_eq!(r.known_range(), Some((0, 960)));
        assert_eq!(r.stats().silence_blocks, 1);
        let mut out = vec![9.0; 960];
        assert_eq!(r.window(0, ms(20), &mut out), Coverage::Full);
        assert!(out[480..].iter().all(|&v| v == 0.0));
        r.reset();
        assert!(r.is_empty());
        assert_eq!(r.known_range(), None);
        assert_eq!(r.stats(), &ReferenceStats::default());
    }
}
