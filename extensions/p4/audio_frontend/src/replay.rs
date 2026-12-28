//! Deterministic offline replay: a synthetic room, virtual clocks and fault
//! injection driving a real [`Frontend`].
//!
//! The replay is L1 evidence (synthetic source, virtual clock). It never
//! touches a device. It exists for three reasons: the integration tests, the
//! `probe --replay` diagnostics (ERLE, near-end preservation, backlog,
//! reference coverage, redacted latency) and the `shared/` artefacts handed to
//! group B (raw 24 kHz PCM16LE plus a frame index JSONL with gaps, wrap and
//! arrival stamps).
//!
//! Room model: the speaker plays `far`; the microphone hears
//! `near + gain·far(t − delay)` plus two late reflections and a noise floor.
//! Device buffers follow a seeded size pattern so 44.1/48 kHz and unequal
//! buffers are exercised exactly like a real callback sequence.

use std::collections::HashMap;
use std::io::Write;
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};

use crate::aec::AecChoice;
use crate::device::RawBlock;
use crate::event::{EventLog, RunMeta};
use crate::json::Json;
use crate::queue::BoundedQueue;
use crate::{Fault, Frame, Frontend, InputBlock, Revoke, RenderBlock, RenderState, RevokeHandle, Sink, Stats};

pub const MS: u64 = 1_000_000;
/// Virtual time origin, so every stamp is well above zero.
pub const T0: u64 = 1_000_000_000;

/// Buffer sizes the device callbacks deliver.
#[derive(Debug, Clone, PartialEq)]
pub enum BufferPattern {
    /// One buffer every `ms` milliseconds.
    Uniform { ms: u64 },
    /// Seeded random sizes in `[min_ms, max_ms]` (never below 1 ms).
    Unequal { min_ms: u64, max_ms: u64, seed: u64 },
}

impl Default for BufferPattern {
    fn default() -> Self {
        BufferPattern::Uniform { ms: 10 }
    }
}

/// A sound source in the synthetic room.
#[derive(Debug, Clone, PartialEq)]
pub struct Segment {
    pub start_ms: u64,
    pub end_ms: u64,
    pub amplitude: f32,
    /// 0 = band-limited noise, otherwise a pure tone at this frequency.
    pub tone_hz: f64,
    pub seed: u64,
}

impl Segment {
    pub fn idle() -> Self {
        Segment { start_ms: 0, end_ms: 0, amplitude: 0.0, tone_hz: 0.0, seed: 0 }
    }

    pub fn noise(start_ms: u64, end_ms: u64, amplitude: f32, seed: u64) -> Self {
        Segment { start_ms, end_ms, amplitude, tone_hz: 0.0, seed }
    }

    pub fn active_at_ms(&self, t_ms: u64) -> bool {
        self.amplitude > 0.0 && t_ms >= self.start_ms && t_ms < self.end_ms
    }
}

/// Which fault to inject.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Inject {
    /// Skip a capture buffer: positions jump (clock gap).
    CaptureGap,
    /// Stamp a capture buffer with another endpoint generation.
    DeviceChange,
    /// Stop delivering render buffers while capture continues.
    ReferenceBreak,
    /// Device queue overflows (more blocks pushed than a bounded queue holds).
    Overflow,
    /// The sink callback itself withdraws the stream (lock / host revoke).
    RevokeInCallback,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FaultPlan {
    pub at_ms: u64,
    pub inject: Inject,
}

/// A complete replay scenario.
#[derive(Debug, Clone, PartialEq)]
pub struct Scenario {
    pub name: String,
    pub device_in_rate: u32,
    pub device_out_rate: u32,
    pub proc_rate: u32,
    pub duration_ms: u64,
    pub channels: u16,
    pub echo_delay_ms: u64,
    pub echo_gain: f32,
    pub noise_floor: f32,
    pub in_buffers: BufferPattern,
    pub out_buffers: BufferPattern,
    pub far: Segment,
    pub near: Segment,
    pub aec: AecChoice,
    pub first_seq: u32,
    pub fault: Option<FaultPlan>,
    /// Output frame indexes (0-based in emission order) to withhold from the
    /// `shared/` artefacts so the consumer sees a gap.
    pub withhold: Vec<u64>,
    /// `(frame index, late_ns)`: frames the consumer sees arriving late.
    pub late_frames: Vec<(u64, u64)>,
}

impl Default for Scenario {
    fn default() -> Self {
        Scenario {
            name: "far-then-near".into(),
            device_in_rate: 48_000,
            device_out_rate: 48_000,
            proc_rate: 48_000,
            duration_ms: 2_000,
            channels: 1,
            echo_delay_ms: 80,
            echo_gain: 0.5,
            noise_floor: 1.0e-5,
            in_buffers: BufferPattern::default(),
            out_buffers: BufferPattern::default(),
            far: Segment::noise(0, 900, 0.5, 7),
            near: Segment::noise(1_100, 1_800, 0.4, 11),
            aec: AecChoice::replay_default(),
            first_seq: 0,
            fault: None,
            withhold: vec![],
            late_frames: vec![],
        }
    }
}

impl Scenario {
    /// Double-talk: near-end speech starts 400 ms into a long utterance.
    pub fn double_talk() -> Self {
        Scenario {
            name: "double-talk".into(),
            far: Segment::noise(0, 1_400, 0.5, 5),
            // Near-end about 10 dB above the echo (0.5 × 0.1), no clipping.
            near: Segment::noise(400, 1_800, 0.5, 13),
            echo_gain: 0.1,
            ..Scenario::default()
        }
    }

    /// Late onset: the speaker is silent for the first 600 ms, so the
    /// canceller has to lock and converge when the far-end starts.
    pub fn late_onset() -> Self {
        Scenario {
            name: "late-onset".into(),
            far: Segment::noise(600, 1_500, 0.5, 7),
            near: Segment::idle(),
            ..Scenario::default()
        }
    }

    pub fn with_fault(mut self, at_ms: u64, inject: Inject) -> Self {
        self.fault = Some(FaultPlan { at_ms, inject });
        self
    }

    /// Parse the JSON form used by `probe --scenario`; missing keys keep the
    /// defaults of [`Scenario::default`].
    pub fn from_json(v: &Json) -> Result<Scenario, String> {
        let d = Scenario::default();
        let mut s = d.clone();
        let u = |k: &str, default: u64| -> Result<u64, String> {
            match v.get(k) {
                None | Some(Json::Null) => Ok(default),
                Some(Json::Int(i)) if *i >= 0 => Ok(*i as u64),
                Some(_) => Err(format!("'{k}' must be a non-negative integer")),
            }
        };
        let f = |k: &str, default: f32| -> Result<f32, String> {
            match v.get(k) {
                None | Some(Json::Null) => Ok(default),
                Some(Json::Int(i)) => Ok(*i as f32),
                Some(Json::Float(x)) => Ok(*x as f32),
                Some(_) => Err(format!("'{k}' must be a number")),
            }
        };
        if let Some(Json::Str(name)) = v.get("name") {
            s.name = name.clone();
        }
        s.device_in_rate = u("device_in_rate", d.device_in_rate as u64)? as u32;
        s.device_out_rate = u("device_out_rate", d.device_out_rate as u64)? as u32;
        s.proc_rate = u("proc_rate", d.proc_rate as u64)? as u32;
        s.duration_ms = u("duration_ms", d.duration_ms)?;
        s.channels = u("channels", d.channels as u64)? as u16;
        s.echo_delay_ms = u("echo_delay_ms", d.echo_delay_ms)?;
        s.echo_gain = f("echo_gain", d.echo_gain)?;
        s.noise_floor = f("noise_floor", d.noise_floor)?;
        s.first_seq = u("first_seq", d.first_seq as u64)? as u32;
        for (key, is_in) in [("in_buffers", true), ("out_buffers", false)] {
            let p = match v.get(key) {
                None | Some(Json::Null) => BufferPattern::default(),
                Some(Json::Int(ms)) => BufferPattern::Uniform { ms: (*ms).max(1) as u64 },
                Some(Json::Obj(_)) => {
                    let o = v.get(key).unwrap();
                    let gi = |k: &str, def: u64| o.get(k).and_then(Json::as_i64).filter(|x| *x >= 0).map(|x| x as u64).unwrap_or(def);
                    let (mut min_ms, mut max_ms) = (gi("min_ms", 3), gi("max_ms", 17));
                    if max_ms < min_ms {
                        std::mem::swap(&mut min_ms, &mut max_ms);
                    }
                    BufferPattern::Unequal { min_ms: min_ms.max(1), max_ms: max_ms.max(1), seed: gi("seed", 3) }
                }
                Some(_) => return Err(format!("'{key}' must be a number or an object")),
            };
            if is_in {
                s.in_buffers = p;
            } else {
                s.out_buffers = p;
            }
        }
        for (key, seg) in [("far", &mut s.far), ("near", &mut s.near)] {
            match v.get(key) {
                Some(Json::Null) => *seg = Segment::idle(),
                None => {}
                Some(Json::Obj(_)) => {
                    let o = v.get(key).unwrap();
                    let gi = |k: &str, def: u64| o.get(k).and_then(Json::as_i64).filter(|x| *x >= 0).map(|x| x as u64).unwrap_or(def);
                    let gf = |k: &str, def: f32| match o.get(k) {
                        Some(Json::Int(i)) => *i as f32,
                        Some(Json::Float(x)) => *x as f32,
                        _ => def,
                    };
                    *seg = Segment {
                        start_ms: gi("start_ms", 0),
                        end_ms: gi("end_ms", 0),
                        amplitude: gf("amplitude", 0.0),
                        tone_hz: gf("tone_hz", 0.0) as f64,
                        seed: gi("seed", 0),
                    };
                }
                Some(_) => return Err(format!("'{key}' must be an object or null")),
            }
        }
        match v.get("aec") {
            None | Some(Json::Null) => {}
            Some(Json::Str(name)) if name == "replay" => s.aec = AecChoice::replay_default(),
            Some(Json::Str(name)) if name == "unsupported" => s.aec = AecChoice::Unsupported,
            Some(_) => return Err("'aec' must be \"replay\" or \"unsupported\"".into()),
        }
        match v.get("fault") {
            None | Some(Json::Null) => s.fault = None,
            Some(Json::Obj(_)) => {
                let o = v.get("fault").unwrap();
                let at = o.get("at_ms").and_then(Json::as_i64).filter(|x| *x >= 0).ok_or("'fault.at_ms' required")? as u64;
                let kind = o.get("inject").and_then(Json::as_str).ok_or("'fault.inject' required")?;
                let inject = match kind {
                    "capture_gap" => Inject::CaptureGap,
                    "device_change" => Inject::DeviceChange,
                    "reference_break" => Inject::ReferenceBreak,
                    "overflow" => Inject::Overflow,
                    "revoke_in_callback" => Inject::RevokeInCallback,
                    other => return Err(format!("unknown fault.inject '{other}'")),
                };
                s.fault = Some(FaultPlan { at_ms: at, inject });
            }
            Some(_) => return Err("'fault' must be an object or null".into()),
        }
        if let Some(Json::Arr(items)) = v.get("withhold") {
            s.withhold = items.iter().filter_map(|j| j.as_i64()).filter(|i| *i >= 0).map(|i| i as u64).collect();
        }
        if let Some(Json::Arr(items)) = v.get("late_frames") {
            for item in items {
                match item {
                    Json::Arr(pair) if pair.len() == 2 => {
                        let (a, b) = (pair[0].as_i64().ok_or("late_frames[0]")?, pair[1].as_i64().ok_or("late_frames[1]")?);
                        if a < 0 || b < 0 {
                            return Err("'late_frames' entries must be non-negative".into());
                        }
                        s.late_frames.push((a as u64, b as u64));
                    }
                    _ => return Err("'late_frames' entries must be [frame_index, late_ns]".into()),
                }
            }
        }
        s.validate()?;
        Ok(s)
    }

    pub fn validate(&self) -> Result<(), String> {
        for r in [self.device_in_rate, self.device_out_rate, self.proc_rate] {
            if !(8_000..=192_000).contains(&r) {
                return Err(format!("rate {r} out of range"));
            }
        }
        if self.proc_rate % 100 != 0 {
            return Err("proc_rate must be a multiple of 100".into());
        }
        if self.channels == 0 || self.channels > 8 {
            return Err("channels must be 1..=8".into());
        }
        if self.duration_ms == 0 || self.duration_ms > 600_000 {
            return Err("duration_ms must be 1..=600000".into());
        }
        Ok(())
    }
}

// ------------------------------------------------------------ synthesiser

/// Position-addressable band-limited noise: a 16-tap boxcar of hashed white
/// noise (first spectral null at rate/16 ≈ 3 kHz, so nearly all energy
/// survives the 24 kHz output), generated from any position without running
/// a filter from the start.
fn noise_at(seed: u64, index: u64) -> f32 {
    let h = |i: u64| -> f32 {
        let mut x = seed.wrapping_mul(0x9e37_79b9_7f4a_7c15).wrapping_add(i.wrapping_mul(0xbf58_476d_1ce4_e5b9));
        x ^= x >> 31;
        x = x.wrapping_mul(0x94d0_49bb_1331_11eb);
        x ^= x >> 29;
        (x >> 11) as f32 / (1u64 << 53) as f32 * 2.0 - 1.0
    };
    let mut acc = 0.0f32;
    for k in 0..16u64 {
        acc += h(index.wrapping_sub(k));
    }
    acc / 4.0 // rms ≈ 0.5
}

/// Value of a segment at an absolute sample index of its device timeline.
fn seg_at(seg: &Segment, rate: u32, index: u64) -> f32 {
    if seg.amplitude <= 0.0 {
        return 0.0;
    }
    let ms = index * 1_000 / rate as u64;
    if !seg.active_at_ms(ms) {
        return 0.0;
    }
    if seg.tone_hz > 0.0 {
        return seg.amplitude * (2.0 * std::f64::consts::PI * seg.tone_hz * index as f64 / rate as f64).sin() as f32;
    }
    // Fade the first and last 5 ms so the segment has no click.
    let idx_in = index.saturating_sub(seg.start_ms * rate as u64 / 1_000);
    let len = (seg.end_ms - seg.start_ms) * rate as u64 / 1_000;
    let fade = (rate as u64 / 200).max(1);
    let env = if idx_in < fade {
        idx_in as f32 / fade as f32
    } else if len.saturating_sub(idx_in) < fade {
        len.saturating_sub(idx_in) as f32 / fade as f32
    } else {
        1.0
    };
    seg.amplitude * env * noise_at(seg.seed, index)
}

pub(crate) fn ns_of(samples: u64, rate: u32) -> u64 {
    (samples as u128 * 1_000_000_000u128 / rate as u128) as u64
}

fn at_ns(t_ns: u64, rate: u32) -> u64 {
    (t_ns as u128 * rate as u128 / 1_000_000_000u128) as u64
}

struct BufferSizes {
    pattern: BufferPattern,
    lcg: u64,
    rate: u32,
}

impl BufferSizes {
    fn new(pattern: &BufferPattern, rate: u32) -> Self {
        let seed = match pattern {
            BufferPattern::Uniform { .. } => 0,
            BufferPattern::Unequal { seed, .. } => seed ^ 0xa5a5_5a5a_5a5a_a5a5,
        };
        BufferSizes { pattern: pattern.clone(), lcg: seed, rate }
    }

    fn next_frames(&mut self) -> u64 {
        let ms = match &self.pattern {
            BufferPattern::Uniform { ms } => (*ms).max(1),
            BufferPattern::Unequal { min_ms, max_ms, .. } => {
                self.lcg = self.lcg.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
                let span = max_ms.saturating_sub(*min_ms) + 1;
                (*min_ms).max(1) + (self.lcg >> 33) % span
            }
        };
        (ms * self.rate as u64 / 1_000).max(1)
    }
}

struct Lcg(u64);

impl Lcg {
    fn next_f32(&mut self) -> f32 {
        self.0 = self.0.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
        ((self.0 >> 33) as f32 / (1u64 << 31) as f32) * 2.0 - 1.0
    }
}

// ----------------------------------------------------------------- runner

/// Measurements over a replay (no audio content).
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Metrics {
    /// Frames whose span lies entirely in a far-only region.
    pub far_only_frames: u64,
    /// Mean echo return loss enhancement over those frames, dB.
    pub erle_far_only_db: Option<f32>,
    /// Frames entirely in a near-only region.
    pub near_only_frames: u64,
    /// `out_rms / mic_rms` over those frames, dB (≈ 0 = preserved).
    pub near_preservation_db: Option<f32>,
    pub double_talk_frames: u64,
    /// `out_rms / mic_rms` over double-talk frames, dB.
    pub double_talk_delta_db: Option<f32>,
    /// Consecutive far-only frames at the far-end onset with less than 20 dB
    /// of suppression (the canceller's transient).
    pub onset_leak_frames: u64,
    /// Processing delay beyond the frame's own 20 ms length (emission time −
    /// (first-sample time + 20 ms)), ms: min/p50/max. The 20 ms frame can only
    /// be complete at its end, so this is the added latency.
    pub delay_ms_min: u64,
    pub delay_ms_p50: u64,
    pub delay_ms_max: u64,
}

/// Result of one replay.
#[derive(Debug, Clone, Default)]
pub struct ReplayResult {
    /// Emitted frames in emission order.
    pub frames: Vec<Frame>,
    /// Virtual time at which each frame was emitted (same order).
    pub emitted_at: Vec<u64>,
    pub revokes: Vec<Revoke>,
    pub capture_buffers: u64,
    pub render_buffers: u64,
    /// What the microphone heard (mono, device rate) — synthetic, test-only.
    pub mic: Vec<f32>,
    /// What the speaker played (mono, device rate) — synthetic, test-only.
    pub far: Vec<f32>,
    pub stats: Stats,
    pub metrics: Metrics,
    /// P4.1 lines written during the run.
    pub events: Vec<String>,
    /// Per-processor-block canceller diagnostics (no audio).
    pub aec_reports: Vec<crate::AecReport>,
}

struct SinkState {
    frames: Vec<Frame>,
    emitted_at: Vec<u64>,
    revokes: Vec<Revoke>,
    revoke_at: Option<u64>,
}

impl SinkState {
    fn new() -> Self {
        SinkState { frames: Vec::new(), emitted_at: Vec::new(), revokes: Vec::new(), revoke_at: None }
    }
}

/// Sink shared between the frontend (DSP side) and the runner.
#[derive(Clone)]
struct SharedSink {
    state: Arc<Mutex<SinkState>>,
    now: Arc<AtomicU64>,
    handle: Arc<Mutex<Option<RevokeHandle>>>,
}

impl SharedSink {
    fn new() -> Self {
        SharedSink {
            state: Arc::new(Mutex::new(SinkState::new())),
            now: Arc::new(AtomicU64::new(T0)),
            handle: Arc::new(Mutex::new(None)),
        }
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, SinkState> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }
}

impl Sink for SharedSink {
    fn frame(&mut self, frame: Frame) -> Result<(), Fault> {
        let now = self.now.load(Ordering::Relaxed);
        let revoke = {
            let mut state = self.lock();
            state.frames.push(frame);
            state.emitted_at.push(now);
            state.revoke_at.is_some_and(|at| now >= at)
        };
        if revoke {
            if let Some(handle) = self.handle.lock().unwrap_or_else(|e| e.into_inner()).as_ref() {
                handle.revoke(Fault::Denied("locked in callback".into()));
            }
        }
        Ok(())
    }

    fn revoke(&mut self, revoke: Revoke) {
        self.lock().revokes.push(revoke);
    }
}

/// Virtual clock shared between the runner and the frontend.
#[derive(Clone)]
struct SharedClock(Arc<AtomicU64>);

impl crate::Clock for SharedClock {
    fn now_ns(&mut self) -> u64 {
        self.0.load(Ordering::Relaxed)
    }
}

fn set_now(t: u64, sink: &SharedSink, clock: &SharedClock) {
    sink.now.store(t, Ordering::Relaxed);
    clock.0.store(t, Ordering::Relaxed);
}

/// Run a scenario through a real [`Frontend`] on a virtual clock.
pub fn run(scenario: &Scenario) -> ReplayResult {
    let s = scenario;
    let in_rate = s.device_in_rate;
    let out_rate = s.device_out_rate;
    let total_in = s.duration_ms * in_rate as u64 / 1_000;
    let total_out = s.duration_ms * out_rate as u64 / 1_000;

    // The room. The speaker plays `far`; the microphone hears a resampled
    // copy of it (so 44.1 kHz and 48 kHz devices see the same wall) through a
    // linear, time-invariant echo path: bulk delay plus two reflections, all
    // integer sample offsets in the microphone's own domain — no sub-sample
    // jitter that a linear canceller could never model.
    let far: Vec<f32> = (0..total_out).map(|i| seg_at(&s.far, out_rate, i)).collect();
    let near: Vec<f32> = (0..total_in).map(|i| seg_at(&s.near, in_rate, i)).collect();
    let far_mic: Vec<f32> = if out_rate == in_rate {
        far.clone()
    } else {
        let mut res = crate::resample::SincResampler::new(out_rate, in_rate);
        let mut out = Vec::with_capacity(total_in as usize + 64);
        res.push(&far, &mut out);
        out
    };
    let bulk = (s.echo_delay_ms * in_rate as u64 / 1_000) as usize;
    let r1 = (7 * in_rate as u64 / 48_000) as usize;
    let r2 = (19 * in_rate as u64 / 48_000) as usize;
    let tap = |i: usize, back: usize, gain: f32| -> f32 {
        i.checked_sub(back).and_then(|j| far_mic.get(j)).map_or(0.0, |v| gain * v)
    };
    let mut floor = Lcg(s.echo_gain.to_bits() as u64 ^ 0x1234_5678);
    let mic: Vec<f32> = (0..total_in as usize)
        .map(|i| {
            near[i]
                + tap(i, bulk, s.echo_gain)
                + tap(i, bulk + r1, s.echo_gain * 0.3)
                + tap(i, bulk + r2, s.echo_gain * 0.15)
                + s.noise_floor * floor.next_f32()
        })
        .collect();

    let sink = SharedSink::new();
    let clock = SharedClock(Arc::new(AtomicU64::new(T0)));
    let runner_clock = clock.clone();
    let config = crate::Config {
        device_in_rate: in_rate,
        device_out_rate: out_rate,
        proc_rate: s.proc_rate,
        aec: s.aec.clone(),
        first_seq: s.first_seq,
        ..crate::Config::default()
    };
    let mut frontend = Frontend::open_with_clock(config, Box::new(sink.clone()), Box::new(clock)).expect("valid scenario config");
    *sink.handle.lock().unwrap_or_else(|e| e.into_inner()) = Some(frontend.revoke_handle());
    if let Some(plan) = &s.fault {
        if plan.inject == Inject::RevokeInCallback {
            sink.lock().revoke_at = Some(T0 + plan.at_ms * MS);
        }
    }
    frontend.set_event_log(EventLog::in_memory(RunMeta::synthetic("replay", "s01", "virtual")));
    let started = frontend.start(&[0x5a; 32], 1);

    let mut capture_buffers = 0u64;
    let mut render_buffers = 0u64;
    let mut aec_reports: Vec<crate::AecReport> = Vec::new();
    if started.is_ok() {
        let mut in_pos = 0u64;
        let mut out_pos = 0u64;
        let mut in_sizes = BufferSizes::new(&s.in_buffers, in_rate);
        let mut out_sizes = BufferSizes::new(&s.out_buffers, out_rate);
        let fault_at_t = s.fault.as_ref().map(|f| T0 + f.at_ms * MS);
        let mut fault_done = false;
        let mut pending_render: Option<Vec<f32>> = None;
        // Both device streams progress on the same wall clock: always feed the
        // stream that is behind in time (the speaker wins ties because its
        // callback runs ahead of the DAC). Buffers are therefore delivered in
        // time order even when their sizes differ.
        while in_pos < total_in || out_pos < total_out || pending_render.is_some() {
            // Times in a common unit: position × the other rate.
            let in_time = in_pos * out_rate as u64;
            let out_time = out_pos * in_rate as u64;
            let feed_render = pending_render.is_some() || (out_pos < total_out && (in_pos >= total_in || out_time <= in_time));
            if feed_render {
                // Build the next render buffer if none is pending.
                if pending_render.is_none() {
                    let len = out_sizes.next_frames().min(total_out - out_pos);
                    let mut pcm = Vec::with_capacity((len * s.channels as u64) as usize);
                    for i in out_pos..out_pos + len {
                        for _ in 0..s.channels {
                            pcm.push(far[i as usize]);
                        }
                    }
                    pending_render = Some(pcm);
                }
                let pcm = pending_render.take().unwrap();
                let len = pcm.len() as u64 / s.channels as u64;
                let t_first = T0 + ns_of(out_pos, out_rate);
                let end = out_pos + len;
                let break_render = s.fault.as_ref().is_some_and(|f| f.inject == Inject::ReferenceBreak && fault_at_t.is_some_and(|a| t_first >= a));
                if !break_render {
                    set_now(T0 + ns_of(end, out_rate), &sink, &runner_clock);
                    let silent = !s.far.active_at_ms(out_pos * 1_000 / out_rate as u64);
                    let _ = frontend.render(RenderBlock {
                        device_epoch: 1,
                        first_sample: out_pos,
                        t_ns: t_first,
                        state: if silent { RenderState::KnownSilence } else { RenderState::Data },
                        rate: out_rate,
                        channels: s.channels,
                        pcm: &pcm,
                    });
                    render_buffers += 1;
                }
                out_pos = end;
                continue;
            }
            if in_pos >= total_in {
                continue;
            }
            let len = in_sizes.next_frames().min(total_in - in_pos);
            let t_first = T0 + ns_of(in_pos, in_rate);
            let end = in_pos + len;
            let due = fault_at_t.is_some_and(|a| t_first >= a);
            let mut epoch = 1u64;
            if due && !fault_done {
                fault_done = true;
                match s.fault.as_ref().map(|f| f.inject) {
                    Some(Inject::CaptureGap) => {
                        // The device dropped one buffer: positions jump.
                        in_pos = end;
                        set_now(T0 + ns_of(end, in_rate), &sink, &runner_clock);
                        let _ = frontend.pump();
                        continue;
                    }
                    Some(Inject::Overflow) => {
                        // The device callback kept pushing into a bounded
                        // queue nobody drained: the overflow is counted and
                        // the stream is withdrawn.
                        let q: BoundedQueue<RawBlock> = BoundedQueue::with_capacity(64);
                        for i in 0..70u64 {
                            let _ = q.push(RawBlock { first_sample: i, t_ns: t_first, rate: in_rate, channels: 1, pcm: vec![0.0; 480], known_silence: false });
                        }
                        frontend.revoke(Fault::Overflow { dropped: q.dropped() });
                    }
                    Some(Inject::DeviceChange) => epoch = 2,
                    _ => {}
                }
            }
            let mut pcm = Vec::with_capacity((len * s.channels as u64) as usize);
            for i in in_pos..end {
                for _ in 0..s.channels {
                    pcm.push(mic[i as usize]);
                }
            }
            set_now(T0 + ns_of(end, in_rate), &sink, &runner_clock);
            let _ = frontend.capture(InputBlock { device_epoch: epoch, first_sample: in_pos, t_ns: t_first, rate: in_rate, channels: s.channels, pcm: &pcm });
            capture_buffers += 1;
            in_pos = end;
            if let Some(rep) = frontend.last_aec_report() {
                aec_reports.push(rep);
            }
        }
        let _ = frontend.stop();
    }
    let events = frontend.take_event_log().map(|log| log.lines()).unwrap_or_default();
    let stats = frontend.stats();
    let snap = sink.lock();
    let mut result = ReplayResult {
        frames: snap.frames.clone(),
        emitted_at: snap.emitted_at.clone(),
        revokes: snap.revokes.clone(),
        capture_buffers,
        render_buffers,
        mic,
        far,
        stats,
        metrics: Metrics::default(),
        events,
        aec_reports,
    };
    drop(snap);
    result.metrics = measure(s, &result);
    result
}

fn rms(samples: &[f32]) -> f32 {
    if samples.is_empty() {
        return 0.0;
    }
    (samples.iter().map(|v| v * v).sum::<f32>() / samples.len() as f32).sqrt()
}

fn mean(v: &[f32]) -> Option<f32> {
    if v.is_empty() {
        None
    } else {
        Some(v.iter().sum::<f32>() / v.len() as f32)
    }
}

fn measure(s: &Scenario, r: &ReplayResult) -> Metrics {
    let mut m = Metrics::default();
    let mut far_acc: Vec<f32> = Vec::new();
    let mut near_acc: Vec<f32> = Vec::new();
    let mut both_acc: Vec<f32> = Vec::new();
    let mut onset_open = true;
    let mut delays: Vec<u64> = Vec::new();
    for (frame, &emitted) in r.frames.iter().zip(&r.emitted_at) {
        let t_ms = frame.t_ns.saturating_sub(T0) / MS;
        let far_active = s.far.active_at_ms(t_ms) && s.far.active_at_ms(t_ms + 19);
        let near_active = s.near.active_at_ms(t_ms) && s.near.active_at_ms(t_ms + 19);
        let i0 = at_ns(frame.t_ns.saturating_sub(T0), s.device_in_rate) as usize;
        let i1 = (i0 + (s.device_in_rate as usize / 50)).min(r.mic.len());
        let mic_rms = rms(&r.mic[i0..i1]);
        let out: Vec<f32> = frame.pcm.iter().map(|v| *v as f32 / 32767.0).collect();
        let out_rms = rms(&out);
        delays.push(emitted.saturating_sub(frame.t_ns + 20 * MS) / MS);
        match (far_active, near_active) {
            (true, false) => {
                m.far_only_frames += 1;
                let er = 20.0 * (mic_rms / out_rms.max(1.0e-9)).log10();
                far_acc.push(er);
                if onset_open {
                    if er < 20.0 {
                        m.onset_leak_frames += 1;
                    } else {
                        onset_open = false;
                    }
                }
            }
            (false, true) => {
                m.near_only_frames += 1;
                near_acc.push(20.0 * (out_rms / mic_rms.max(1.0e-9)).log10());
            }
            (true, true) => {
                m.double_talk_frames += 1;
                both_acc.push(20.0 * (out_rms / mic_rms.max(1.0e-9)).log10());
            }
            _ => {}
        }
    }
    m.erle_far_only_db = mean(&far_acc);
    m.near_preservation_db = mean(&near_acc);
    m.double_talk_delta_db = mean(&both_acc);
    delays.sort_unstable();
    if let (Some(&first), Some(&last)) = (delays.first(), delays.last()) {
        m.delay_ms_min = first;
        m.delay_ms_max = last;
        m.delay_ms_p50 = delays[(delays.len() * 50 / 100).min(delays.len() - 1)];
    }
    m
}

// ---------------------------------------------------------------- shared

/// What [`write_shared`] produced.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Shared {
    pub frames_total: u64,
    pub frames_delivered: u64,
    pub bytes: u64,
    pub withheld: Vec<u64>,
    pub first_seq: u32,
    pub wrap: bool,
    /// FNV-1a 64 of the delivered PCM (integrity check for group B).
    pub pcm_fnv1a64: u64,
}

/// Write the `shared/` artefacts: `out.pcm` (raw PCM16LE 24 kHz mono, only
/// the frames a consumer would receive) and `frames.jsonl` (one line per
/// received frame in arrival order: seq, first_sample, t_ns, emitted_at_ns,
/// arrive_at_ns, bytes, result). `manifest.json` lists what was withheld.
pub fn write_shared(dir: &Path, s: &Scenario, r: &ReplayResult) -> std::io::Result<Shared> {
    std::fs::create_dir_all(dir)?;
    let late: HashMap<u64, u64> = s.late_frames.iter().copied().collect();
    let mut arrival: Vec<(u64, u64, usize, &Frame)> = Vec::new(); // arrive, emitted, index, frame
    let mut withheld = Vec::new();
    for (i, frame) in r.frames.iter().enumerate() {
        if s.withhold.contains(&(i as u64)) {
            withheld.push(i as u64);
            continue;
        }
        let emitted = r.emitted_at[i];
        let arrive = emitted + late.get(&(i as u64)).copied().unwrap_or(0);
        arrival.push((arrive, emitted, i, frame));
    }
    arrival.sort_by_key(|(a, _, i, _)| (*a, *i));
    let mut pcm_file = std::fs::File::create(dir.join("out.pcm"))?;
    let mut index = std::fs::File::create(dir.join("frames.jsonl"))?;
    let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
    let mut bytes = 0u64;
    let mut seqs: Vec<u32> = Vec::new();
    for (arrive, emitted, _, frame) in &arrival {
        let raw = frame.to_le_bytes();
        pcm_file.write_all(&raw)?;
        for b in raw {
            hash ^= b as u64;
            hash = hash.wrapping_mul(0x0000_0100_0000_01b3);
        }
        bytes += raw.len() as u64;
        seqs.push(frame.seq);
        let line = Json::obj(vec![
            ("seq", Json::Int(frame.seq as i64)),
            ("first_sample", Json::Int(frame.first_sample as i64)),
            ("t_ns", Json::Int(frame.t_ns as i64)),
            ("emitted_at_ns", Json::Int(*emitted as i64)),
            ("arrive_at_ns", Json::Int(*arrive as i64)),
            ("bytes", Json::Int(raw.len() as i64)),
            ("result", Json::Str("ok".into())),
            ("stream", Json::Str(frame.key.prefix())),
        ]);
        writeln!(index, "{line}")?;
    }
    let wrap = seqs.windows(2).any(|w| w[1] < w[0]);
    let revokes: Vec<Json> = r
        .revokes
        .iter()
        .map(|rv| {
            Json::obj(vec![
                ("reason", Json::Str(rv.reason.code().to_owned())),
                ("last_seq", rv.last_seq.map_or(Json::Null, |q| Json::Int(q as i64))),
                ("result", Json::Str(rv.reason.event_result().as_str().to_owned())),
            ])
        })
        .collect();
    let manifest = Json::obj(vec![
        ("scenario", Json::Str(s.name.clone())),
        ("revokes", Json::Arr(revokes)),
        ("rate", Json::Int(crate::OUT_RATE as i64)),
        ("channels", Json::Int(1)),
        ("format", Json::Str("pcm16le".into())),
        ("frame_samples", Json::Int(crate::FRAME_SAMPLES as i64)),
        ("frame_bytes", Json::Int(crate::FRAME_BYTES as i64)),
        ("frames_total", Json::Int(r.frames.len() as i64)),
        ("frames_delivered", Json::Int(seqs.len() as i64)),
        ("withheld_frame_indexes", Json::Arr(withheld.iter().map(|w| Json::Int(*w as i64)).collect())),
        ("first_seq", Json::Int(s.first_seq as i64)),
        ("seq_wraps", Json::Bool(wrap)),
        ("bytes", Json::Int(bytes as i64)),
        ("fnv1a64", Json::Str(format!("{hash:016x}"))),
        ("level", Json::Str("L1".into())),
        ("source", Json::Str("synthetic".into())),
    ]);
    std::fs::write(dir.join("manifest.json"), manifest.to_string() + "\n")?;
    Ok(Shared {
        frames_total: r.frames.len() as u64,
        frames_delivered: seqs.len() as u64,
        bytes,
        withheld,
        first_seq: s.first_seq,
        wrap,
        pcm_fnv1a64: hash,
    })
}
