//! Sample clocks: device sample position ↔ monotonic nanoseconds.
//!
//! Every device block arrives with two independent facts: a sample position on
//! the device timeline and the monotonic instant that sample was captured or
//! will be played. [`SampleClock`] keeps them consistent:
//!
//! * continuity — positions must be adjacent (a hole is a [`Continuity::Gap`],
//!   a rewind is an [`ClockFault::Overlap`]);
//! * agreement — the timestamp must match the previous anchor within
//!   `max_skew_ns` ([`ClockFault::Skew`]);
//! * drift — the measured sample rate against the monotonic clock must stay
//!   inside `max_drift_ppm` once enough time has been observed
//!   ([`ClockFault::Drift`]).
//!
//! The clock also answers the two conversions the frontend needs to line the
//! playback reference up with the microphone: *when* did sample N happen and
//! *which* sample was current at instant T. Both device timelines (microphone
//! and speaker) are mapped on the same monotonic clock, so cross-device drift
//! is handled by converting through time instead of comparing raw positions.
//!
//! No platform code: [`monotonic_ns`] uses `std::time::Instant`, and tests use
//! [`VirtualClock`] so everything is deterministic.

use std::time::Instant;

/// Nanoseconds since an arbitrary process-wide origin (strictly monotonic).
pub fn monotonic_ns() -> u64 {
    static ORIGIN: std::sync::OnceLock<Instant> = std::sync::OnceLock::new();
    let origin = ORIGIN.get_or_init(Instant::now);
    origin.elapsed().as_nanos() as u64
}

/// Time source used by the frontend for event stamps and lag timeouts.
pub trait Clock: Send {
    fn now_ns(&mut self) -> u64;
    /// Whether stamps carry a real calibration error (virtual clocks do not).
    fn calibrated(&self) -> bool {
        false
    }
}

/// Real monotonic clock.
#[derive(Debug, Default, Clone, Copy)]
pub struct SystemClock;

impl Clock for SystemClock {
    fn now_ns(&mut self) -> u64 {
        monotonic_ns()
    }

    fn calibrated(&self) -> bool {
        true
    }
}

/// Deterministic clock advanced by the test or replay driver.
#[derive(Debug, Default, Clone, Copy)]
pub struct VirtualClock {
    now: u64,
}

impl VirtualClock {
    pub fn new(start: u64) -> Self {
        VirtualClock { now: start }
    }

    pub fn set(&mut self, now: u64) {
        self.now = now;
    }

    pub fn advance(&mut self, ns: u64) {
        self.now = self.now.saturating_add(ns);
    }

    pub fn now(&self) -> u64 {
        self.now
    }
}

impl Clock for VirtualClock {
    fn now_ns(&mut self) -> u64 {
        self.now
    }
}

/// Tolerances of a [`SampleClock`].
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ClockLimits {
    /// How far a block's timestamp may disagree with the position-derived
    /// instant before it counts as a clock fault. Device timestamps jitter by
    /// a fraction of a buffer; 20 ms is generous for 10 ms periods.
    pub max_skew_ns: u64,
    /// Largest accepted device-clock drift against the monotonic clock.
    pub max_drift_ppm: u32,
    /// Minimum observation time before the drift estimate is trusted.
    pub drift_window_ns: u64,
}

impl Default for ClockLimits {
    fn default() -> Self {
        ClockLimits {
            max_skew_ns: 20_000_000,
            max_drift_ppm: 2_000,
            drift_window_ns: 2_000_000_000,
        }
    }
}

/// One device block as the device layer observed it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BlockStamp {
    /// First frame on the device timeline (frames, not bytes).
    pub first_sample: u64,
    /// Monotonic instant of `first_sample`: capture instant for input, the
    /// instant the frame reaches the DAC for output.
    pub t_ns: u64,
    /// Frames in the block.
    pub len: u32,
}

/// Position continuity of a block relative to the previous one.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Continuity {
    Continuous,
    /// Frames are missing between the previous block and this one.
    Gap { missing: u64, gap_ns: u64 },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ClockFault {
    /// Frames are missing (reported through [`Continuity::Gap`] by
    /// [`SampleClock::check`]; this variant is returned by strict callers).
    Gap { expected: u64, got: u64, missing: u64 },
    /// The position went backwards or repeated frames.
    Overlap { expected: u64, got: u64 },
    /// The timestamp disagrees with the position-derived instant.
    Skew { expected_t_ns: u64, got_t_ns: u64, delta_ns: i64 },
    /// The device clock runs at the wrong rate against the monotonic clock.
    Drift { ppm: i64 },
}

impl ClockFault {
    pub fn detail(&self) -> String {
        match self {
            ClockFault::Gap { expected, got, missing } => {
                format!("gap: expected sample {expected}, got {got}, missing {missing}")
            }
            ClockFault::Overlap { expected, got } => {
                format!("position rewound: expected {expected}, got {got}")
            }
            ClockFault::Skew { expected_t_ns, got_t_ns, delta_ns } => {
                format!("timestamp skew: expected {expected_t_ns} ns, got {got_t_ns} ns, delta {delta_ns}")
            }
            ClockFault::Drift { ppm } => format!("clock drift {ppm} ppm"),
        }
    }
}

/// Result of accepting a block.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ClockInfo {
    /// `t_ns` minus the position-derived instant (signed).
    pub skew_ns: i64,
    /// Current drift estimate (signed, parts per million).
    pub drift_ppm: i64,
    /// Conservative uncertainty of the block's instant on the monotonic
    /// timeline: at least half a buffer, more if the skew says so.
    pub error_ns: u64,
    /// Duration of the block in nanoseconds.
    pub block_ns: u64,
}

#[derive(Debug, Clone, Copy)]
struct Anchor {
    end_sample: u64,
    end_t_ns: u64,
}

/// Online least-squares slope of sample position against time.
#[derive(Debug, Default, Clone, Copy)]
struct DriftEstimate {
    n: u64,
    first_t_ns: u64,
    mean_t: f64,
    mean_s: f64,
    cov_ts: f64,
    var_t: f64,
    ppm: i64,
}

impl DriftEstimate {
    fn push(&mut self, t_ns: u64, sample: u64) {
        if self.n == 0 {
            self.first_t_ns = t_ns;
        }
        let t = (t_ns.saturating_sub(self.first_t_ns)) as f64 / 1e9;
        let s = sample as f64;
        self.n += 1;
        let n = self.n as f64;
        let dt = t - self.mean_t;
        let ds = s - self.mean_s;
        self.mean_t += dt / n;
        self.mean_s += ds / n;
        self.cov_ts += dt * (s - self.mean_s);
        self.var_t += dt * (t - self.mean_t);
    }

    fn ppm(&self) -> i64 {
        self.ppm
    }
}

/// Tracks one device timeline (microphone or speaker).
#[derive(Debug, Clone)]
pub struct SampleClock {
    rate: u32,
    limits: ClockLimits,
    anchor: Option<Anchor>,
    first: Option<Anchor>,
    drift: DriftEstimate,
    blocks: u64,
}

impl SampleClock {
    pub fn new(rate: u32, limits: ClockLimits) -> Self {
        SampleClock {
            rate: rate.max(1),
            limits,
            anchor: None,
            first: None,
            drift: DriftEstimate::default(),
            blocks: 0,
        }
    }

    pub fn rate(&self) -> u32 {
        self.rate
    }

    pub fn reset(&mut self) {
        self.anchor = None;
        self.first = None;
        self.drift = DriftEstimate::default();
        self.blocks = 0;
    }

    pub fn blocks(&self) -> u64 {
        self.blocks
    }

    pub fn anchored(&self) -> bool {
        self.anchor.is_some()
    }

    /// First block seen after [`SampleClock::reset`] (start of the timeline).
    pub fn origin(&self) -> Option<(u64, u64)> {
        self.first.map(|a| (a.end_sample, a.end_t_ns))
    }

    /// Nanoseconds per frame at this rate (may be fractional; rounded down).
    pub fn ns_per_sample(&self) -> f64 {
        1_000_000_000.0 / self.rate as f64
    }

    pub fn block_ns(&self, frames: u64) -> u64 {
        (frames as u128 * 1_000_000_000u128 / self.rate as u128) as u64
    }

    /// Check a block against the previous one. A hole in the positions is
    /// reported as [`Continuity::Gap`] (the caller decides whether that is
    /// silence or a fault); a rewind, a timestamp disagreement or excessive
    /// drift is an error.
    pub fn check(&mut self, s: BlockStamp) -> Result<(ClockInfo, Continuity), ClockFault> {
        let block_ns = self.block_ns(s.len as u64);
        let Some(a) = self.anchor else {
            self.anchor_block(s, block_ns);
            return Ok((
                ClockInfo { skew_ns: 0, drift_ppm: 0, error_ns: block_ns / 2, block_ns },
                Continuity::Continuous,
            ));
        };
        let continuity = if s.first_sample > a.end_sample {
            let missing = s.first_sample - a.end_sample;
            Continuity::Gap { missing, gap_ns: self.block_ns(missing) }
        } else if s.first_sample < a.end_sample {
            return Err(ClockFault::Overlap { expected: a.end_sample, got: s.first_sample });
        } else {
            Continuity::Continuous
        };
        let delta_ns = s.t_ns as i128 - a.end_t_ns as i128;
        if delta_ns.unsigned_abs() > self.limits.max_skew_ns as u128 {
            return Err(ClockFault::Skew {
                expected_t_ns: a.end_t_ns,
                got_t_ns: s.t_ns,
                delta_ns: delta_ns as i64,
            });
        }
        let info = self.anchor_block(s, block_ns);
        // Drift is only judged once enough time has been observed.
        if let Some(first) = self.first {
            let observed = (s.t_ns + block_ns).saturating_sub(first.end_t_ns);
            if observed >= self.limits.drift_window_ns {
                let ppm = self.drift.estimate(self.rate);
                let info_drift = ppm;
                if info_drift.unsigned_abs() > self.limits.max_drift_ppm as u64 {
                    return Err(ClockFault::Drift { ppm: info_drift });
                }
                return Ok((ClockInfo { drift_ppm: info_drift, ..info }, continuity));
            }
        }
        Ok((info, continuity))
    }

    fn anchor_block(&mut self, s: BlockStamp, block_ns: u64) -> ClockInfo {
        let end_sample = s.first_sample + s.len as u64;
        let end_t_ns = s.t_ns + block_ns;
        let skew_ns = match self.anchor {
            Some(a) => (s.t_ns as i128 - a.end_t_ns as i128) as i64,
            None => 0,
        };
        self.anchor = Some(Anchor { end_sample, end_t_ns });
        if self.first.is_none() {
            self.first = self.anchor;
        }
        self.drift.push(end_t_ns, end_sample);
        self.blocks += 1;
        let error_ns = (block_ns / 2).max(skew_ns.unsigned_abs());
        ClockInfo { skew_ns, drift_ppm: self.drift.ppm(), error_ns, block_ns }
    }

    /// Monotonic instant of a frame on this timeline (extrapolates both ways).
    pub fn t_ns_of(&self, sample: u64) -> Option<u64> {
        let a = self.anchor?;
        let delta = sample as i128 - a.end_sample as i128;
        let ns = delta * 1_000_000_000i128 / self.rate as i128;
        Some((a.end_t_ns as i128 + ns).max(0) as u64)
    }

    /// Monotonic instant of a fractional frame position (resampler phases).
    pub fn t_ns_of_f(&self, sample: f64) -> Option<f64> {
        let a = self.anchor?;
        Some(a.end_t_ns as f64 + (sample - a.end_sample as f64) * 1e9 / self.rate as f64)
    }

    /// Fractional frame current at a monotonic instant.
    pub fn sample_at(&self, t_ns: u64) -> Option<f64> {
        let a = self.anchor?;
        let dt_ns = t_ns as i128 - a.end_t_ns as i128;
        Some(a.end_sample as f64 + dt_ns as f64 * self.rate as f64 / 1e9)
    }

    /// Duration of the observed timeline in nanoseconds (last anchor − first).
    pub fn observed_ns(&self) -> u64 {
        match (self.first, self.anchor) {
            (Some(f), Some(a)) => a.end_t_ns.saturating_sub(f.end_t_ns),
            _ => 0,
        }
    }
}

impl DriftEstimate {
    fn estimate(&mut self, rate: u32) -> i64 {
        if self.n < 8 || self.var_t <= 1e-9 {
            return self.ppm;
        }
        let slope = self.cov_ts / self.var_t;
        if slope <= 0.0 {
            return self.ppm;
        }
        let ppm = ((slope - rate as f64) / rate as f64 * 1e6).round() as i64;
        self.ppm = ppm;
        ppm
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ms(x: u64) -> u64 {
        x * 1_000_000
    }

    #[test]
    fn continuous_blocks_are_accepted_and_map_time() {
        let mut c = SampleClock::new(48_000, ClockLimits::default());
        let (info, cont) = c.check(BlockStamp { first_sample: 0, t_ns: ms(10), len: 480 }).unwrap();
        assert_eq!(cont, Continuity::Continuous);
        assert_eq!(info.error_ns, ms(5));
        assert_eq!(c.t_ns_of(480), Some(ms(20)));
        assert_eq!(c.t_ns_of(0), Some(ms(10)));
        assert_eq!(c.sample_at(ms(25)), Some(720.0));
        let (_, cont) = c.check(BlockStamp { first_sample: 480, t_ns: ms(20), len: 480 }).unwrap();
        assert_eq!(cont, Continuity::Continuous);
    }

    #[test]
    fn gap_is_reported_not_fatal() {
        let mut c = SampleClock::new(48_000, ClockLimits::default());
        c.check(BlockStamp { first_sample: 0, t_ns: 0, len: 480 }).unwrap();
        let (_, cont) = c.check(BlockStamp { first_sample: 960, t_ns: ms(20), len: 480 }).unwrap();
        assert_eq!(cont, Continuity::Gap { missing: 480, gap_ns: ms(10) });
        // After the gap the clock is re-anchored on the new block.
        let (_, cont) = c.check(BlockStamp { first_sample: 1440, t_ns: ms(30), len: 480 }).unwrap();
        assert_eq!(cont, Continuity::Continuous);
    }

    #[test]
    fn rewind_and_skew_are_faults() {
        let mut c = SampleClock::new(48_000, ClockLimits::default());
        c.check(BlockStamp { first_sample: 480, t_ns: ms(10), len: 480 }).unwrap();
        let err = c.check(BlockStamp { first_sample: 480, t_ns: ms(20), len: 480 }).unwrap_err();
        assert!(matches!(err, ClockFault::Overlap { expected: 960, got: 480 }));
        // Same position, timestamp 100 ms late: skew.
        let err = c.check(BlockStamp { first_sample: 960, t_ns: ms(120), len: 480 }).unwrap_err();
        assert!(matches!(err, ClockFault::Skew { delta_ns, .. } if delta_ns == ms(100) as i64));
    }

    #[test]
    fn drift_is_detected_after_the_window() {
        let mut c = SampleClock::new(48_000, ClockLimits::default());
        // Device runs 1 % fast: 48480 samples per second of monotonic time.
        let mut t = 0u64;
        for i in 0..400 {
            let first = (i as u64) * 480;
            t += 480 * 1_000_000_000 / 48_480;
            let res = c.check(BlockStamp { first_sample: first, t_ns: t, len: 480 });
            if t < 2_000_000_000 {
                assert!(res.is_ok(), "t={t}");
            } else if let Err(e) = res {
                assert!(matches!(e, ClockFault::Drift { ppm } if ppm > 9_000), "{e:?}");
            }
        }
    }

    #[test]
    fn virtual_clock_is_deterministic() {
        let mut v = VirtualClock::new(5);
        assert_eq!(v.now_ns(), 5);
        v.advance(7);
        assert_eq!(Clock::now_ns(&mut v), 12);
        v.set(1);
        assert_eq!(v.now(), 1);
    }
}
