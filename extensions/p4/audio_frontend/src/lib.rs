//! V3.5 P4 group A — trusted microphone frames with a synchronized playback
//! reference (interface P4.1).
//!
//! What this crate guarantees, and what it does not:
//!
//! * **Provenance.** Every [`Frame`] carries the [`StreamKey`] it was produced
//!   under. The key is minted only by [`Frontend::start`] from the host's
//!   nonce, both endpoint generations and the capture epoch; after
//!   [`Revoke`], [`Frontend::authorized`] is `false` for it and no further
//!   frame is emitted. A key cannot be constructed outside the frontend
//!   (`StreamKey` has no public constructor) — the mainline must check
//!   `authorized(key)` in-process, never a key string that came back on a wire.
//! * **Continuity.** Device positions and monotonic stamps are checked on
//!   both paths ([`clock`]). A hole in the microphone positions, a timestamp
//!   that disagrees with the positions, a clock that drifts, a device
//!   generation that changed, a reference window that is not fully known, an
//!   overflowed queue: each revokes the stream and says why ([`Fault`]).
//!   Nothing is papered over with silence.
//! * **Reference.** The speaker path is resampled to the processor rate and
//!   kept in a [`reference::ReferenceRing`] indexed by time. Known silence
//!   (host output idle) is data; a reference that is late, missing or from
//!   another device is *lost* and revokes.
//! * **Echo cancellation.** [`aec`] provides a delay-based reference
//!   subtractor (deterministic, testable) and an explicit [`aec::Unsupported`]
//!   that refuses instead of passing audio through.
//!
//! Processing order per 10 ms processor block: reference first, then capture,
//! then resampling to 24 kHz with phase carried across packets. The audio
//! callbacks themselves only push into a bounded queue (see [`queue`] and the
//! `wasapi` backend); `render`/`capture` run on the DSP worker.
//!
//! The pure-logic core has no dependencies. `integration.md` in the package
//! root describes the mainline wiring (`open_audio(session)`,
//! `identity()`, `authorized()`, `clean()`, `on_revoke()`, `close()`).

pub mod aec;
pub mod clock;
pub mod device;
pub mod event;
pub mod json;
pub mod queue;
pub mod reference;
pub mod replay;
pub mod resample;

use std::collections::VecDeque;
use std::num::NonZeroU128;
use std::sync::{Arc, Mutex};

pub use crate::aec::{AecChoice, AecReport, AecStats, Canceller, Unsupported as AecUnsupported};
pub use crate::clock::{Clock, ClockLimits, SystemClock, VirtualClock};
use crate::clock::{BlockStamp, ClockInfo, Continuity, SampleClock};
use crate::reference::{Coverage, ReferenceRing, ReferenceStats, RingError};
use crate::resample::SincResampler;

/// Cross-group data contract version this producer emits.
pub const SCHEMA: &str = "p4.1";
/// Producer letter of this package.
pub const PRODUCER: &str = "A";
/// Brain audio rate.
pub const OUT_RATE: u32 = 24_000;
/// 20 ms at 24 kHz.
pub const FRAME_SAMPLES: usize = 480;
/// PCM16LE mono, 20 ms.
pub const FRAME_BYTES: usize = 960;
/// Processor block duration.
pub const PROC_BLOCK_MS: u32 = 10;

/// Events this producer owns. `audio.onset`, `speech.end`, `frame.ready` and
/// the other decision events belong to the mainline.
pub const EVENTS: [&str; 3] = ["capture.changed", "capture.revoked", "timebase.sample"];

// ------------------------------------------------------------------ faults

/// Why a stream cannot be trusted. Returned from calls and carried in
/// [`Revoke::reason`]. The six contract reasons are `Denied`,
/// `DeviceChanged`, `ReferenceLost`, `ClockGap`, `Overflow`, `Unsupported`;
/// `Invalid`, `NotStarted` and `Stopped` are local state outcomes.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Fault {
    /// Authority withdrawn (host, lock, session, stale epoch).
    Denied(String),
    /// An endpoint generation or format changed under the stream.
    DeviceChanged(String),
    /// The playback reference is late, incomplete or from another device.
    ReferenceLost(String),
    /// Device positions or timestamps broke continuity.
    ClockGap(String),
    /// A bounded queue or the sink could not take more.
    Overflow { dropped: u64 },
    /// No canceller / backend bound for the requested mode.
    Unsupported(String),
    /// Malformed block or argument.
    Invalid(String),
    /// `capture` called while no stream is started.
    NotStarted,
    /// Normal `stop()`; delivered once as a revoke so consumers drop the key.
    Stopped,
}

impl Fault {
    /// Stable snake_case code for events.
    pub fn code(&self) -> &'static str {
        match self {
            Fault::Denied(_) => "denied",
            Fault::DeviceChanged(_) => "device_changed",
            Fault::ReferenceLost(_) => "reference_lost",
            Fault::ClockGap(_) => "clock_gap",
            Fault::Overflow { .. } => "overflow",
            Fault::Unsupported(_) => "unsupported",
            Fault::Invalid(_) => "invalid",
            Fault::NotStarted => "not_started",
            Fault::Stopped => "stopped",
        }
    }

    pub fn detail(&self) -> String {
        match self {
            Fault::Overflow { dropped } => format!("{dropped} dropped"),
            Fault::NotStarted => "no stream started".to_owned(),
            Fault::Stopped => "stopped".to_owned(),
            Fault::Denied(d)
            | Fault::DeviceChanged(d)
            | Fault::ReferenceLost(d)
            | Fault::ClockGap(d)
            | Fault::Unsupported(d)
            | Fault::Invalid(d) => d.clone(),
        }
    }

    /// P4.1 result for an event describing this fault.
    pub fn event_result(&self) -> event::Outcome {
        match self {
            Fault::Denied(_) => event::Outcome::Blocked,
            Fault::DeviceChanged(_) | Fault::ReferenceLost(_) | Fault::ClockGap(_) | Fault::Overflow { .. } => {
                event::Outcome::Failed
            }
            Fault::Unsupported(_) => event::Outcome::Blocked,
            Fault::Invalid(_) => event::Outcome::Failed,
            Fault::NotStarted => event::Outcome::Blocked,
            Fault::Stopped => event::Outcome::Ok,
        }
    }
}

impl std::fmt::Display for Fault {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}: {}", self.code(), self.detail())
    }
}

impl std::error::Error for Fault {}

// -------------------------------------------------------------------- key

/// Opaque, unforgeable-in-process handle of one capture stream.
///
/// Bound values: the host's random session nonce, the input and output
/// endpoint generations and the capture epoch, hashed with a per-process
/// secret. The type has no public constructor and `Debug` prints only a
/// short prefix. Use [`StreamKey::to_hex`] only to hand the mainline an
/// `identity()` string it can compare; authorisation is decided by
/// [`Frontend::authorized`], never by parsing this back.
#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub struct StreamKey(NonZeroU128);

impl StreamKey {
    fn derive(secret: &Secret, nonce: &[u8], input_epoch: u64, output_epoch: u64, capture_epoch: u64, serial: u64) -> Self {
        use std::hash::{BuildHasher, Hasher};
        let feed = |state: &std::collections::hash_map::RandomState| {
            let mut h = state.build_hasher();
            h.write(b"p4.1/A/stream-key/v1");
            h.write(nonce);
            h.write(&input_epoch.to_le_bytes());
            h.write(&output_epoch.to_le_bytes());
            h.write(&capture_epoch.to_le_bytes());
            h.write(&serial.to_le_bytes());
            h.finish()
        };
        let hi = feed(&secret.a) as u128;
        let lo = feed(&secret.b) as u128;
        StreamKey(NonZeroU128::new((hi << 64) | lo).unwrap_or(NonZeroU128::MIN))
    }

    /// Hexadecimal form for the mainline's `identity()` comparison.
    pub fn to_hex(&self) -> String {
        format!("{:032x}", self.0)
    }

    /// Short, non-identifying prefix for diagnostics.
    pub fn prefix(&self) -> String {
        format!("{:04x}", (self.0.get() >> 112) as u16)
    }
}

impl std::fmt::Debug for StreamKey {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "StreamKey({})", self.prefix())
    }
}

impl std::fmt::Display for StreamKey {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.prefix())
    }
}

#[derive(Default, Clone)]
struct Secret {
    a: std::collections::hash_map::RandomState,
    b: std::collections::hash_map::RandomState,
}

// ------------------------------------------------------------------ types

/// How a hole in the render (speaker) positions is treated.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum GapPolicy {
    /// A hole means the device played nothing for that interval: push known
    /// silence so the time base stays continuous. Choose this only when the
    /// render source itself cannot deliver while silent (classic loopback).
    FillSilence,
    /// A hole is a broken reference: revoke.
    #[default]
    Revoke,
}

/// Content state of a render block.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum RenderState {
    /// The device consumed these samples as given.
    #[default]
    Data,
    /// Known digital silence by construction (idle, mute, stop, underrun).
    KnownSilence,
}

/// One block from the speaker path (DSP worker entry).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct RenderBlock<'a> {
    pub device_epoch: u64,
    pub first_sample: u64,
    pub t_ns: u64,
    pub rate: u32,
    pub channels: u16,
    pub state: RenderState,
    /// Interleaved samples.
    pub pcm: &'a [f32],
}

/// One block from the microphone path (DSP worker entry).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct InputBlock<'a> {
    pub device_epoch: u64,
    pub first_sample: u64,
    pub t_ns: u64,
    pub rate: u32,
    pub channels: u16,
    /// Interleaved samples.
    pub pcm: &'a [f32],
}

impl InputBlock<'_> {
    pub fn frames(&self) -> u32 {
        if self.channels == 0 {
            0
        } else {
            (self.pcm.len() / self.channels as usize) as u32
        }
    }
}

/// Trusted output: mono PCM16LE, 20 ms, 480 samples, 960 bytes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Frame {
    pub key: StreamKey,
    /// Wraps at `u32::MAX`; a consumer detects loss as `next != prev + 1`.
    pub seq: u32,
    /// Output-timeline index of `pcm[0]`; +480 per frame.
    pub first_sample: u64,
    /// Monotonic instant of `pcm[0]`.
    pub t_ns: u64,
    pub pcm: [i16; FRAME_SAMPLES],
}

impl Frame {
    /// Exactly 960 bytes, little-endian.
    pub fn to_le_bytes(&self) -> [u8; FRAME_BYTES] {
        let mut out = [0u8; FRAME_BYTES];
        for (i, s) in self.pcm.iter().enumerate() {
            out[i * 2..i * 2 + 2].copy_from_slice(&s.to_le_bytes());
        }
        out
    }
}

/// Withdrawal of a stream. `last_seq` is the last frame the sink received
/// under `key` (`None` if no frame was emitted); a consumer holding a higher
/// seq saw a frame it must now discard, a lower one missed everything after.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Revoke {
    pub key: StreamKey,
    pub reason: Fault,
    pub last_seq: Option<u32>,
}

/// What the sink receives.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Out {
    Frame(Frame),
    Revoke(Revoke),
}

/// Consumer of trusted frames and revocations. Called on the DSP worker
/// (synchronously inside [`Frontend::capture`]); must not block on models.
/// Returning [`Err`] from `frame` rejects the frame and revokes the stream
/// with that fault.
pub trait Sink: Send {
    fn frame(&mut self, frame: Frame) -> Result<(), Fault>;
    fn revoke(&mut self, revoke: Revoke);
}

impl<F> Sink for F
where
    F: FnMut(Out) -> Result<(), Fault> + Send,
{
    fn frame(&mut self, frame: Frame) -> Result<(), Fault> {
        self(Out::Frame(frame))
    }

    fn revoke(&mut self, revoke: Revoke) {
        let _ = self(Out::Revoke(revoke));
    }
}

/// Shared handle to withdraw a stream from any thread (sink callback, device
/// notification, host). Checked before every block and every frame.
#[derive(Clone, Default)]
pub struct RevokeHandle {
    pending: Arc<(Mutex<Option<Fault>>, std::sync::atomic::AtomicBool)>,
}

impl RevokeHandle {
    pub fn revoke(&self, reason: Fault) {
        if let Ok(mut slot) = self.pending.0.lock() {
            if slot.is_none() {
                *slot = Some(reason);
            }
        }
        self.pending.1.store(true, std::sync::atomic::Ordering::Release);
    }

    pub fn requested(&self) -> bool {
        self.pending.1.load(std::sync::atomic::Ordering::Acquire)
    }

    fn take(&self) -> Option<Fault> {
        if !self.requested() {
            return None;
        }
        self.pending.0.lock().ok()?.take()
    }
}

impl std::fmt::Debug for RevokeHandle {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("RevokeHandle").field("requested", &self.requested()).finish()
    }
}

/// Number of frames missing between two consecutively *received* seqs,
/// following the u32 wrap. `None` when `next` is not ahead of `prev`
/// (duplicate, old frame or more than 2^31 ahead), `Some(0)` when adjacent.
pub fn missing_between(prev: u32, next: u32) -> Option<u32> {
    let delta = next.wrapping_sub(prev);
    if delta != 0 && delta < 0x8000_0000 {
        Some(delta - 1)
    } else {
        None
    }
}

/// Output-timeline sample range of a frame, half-open `[first, end)`.
pub fn sample_range(frame: &Frame) -> (u64, u64) {
    (frame.first_sample, frame.first_sample + FRAME_SAMPLES as u64)
}

// ----------------------------------------------------------------- config

/// Frontend configuration.
#[derive(Debug, Clone, PartialEq)]
pub struct Config {
    /// Native rate of the microphone stream as the device delivers it.
    pub device_in_rate: u32,
    /// Native rate of the speaker (reference) stream.
    pub device_out_rate: u32,
    /// Canceller rate; must be a multiple of 100 (exact 10 ms blocks) and a
    /// multiple of 50. 48 000 or 44 100.
    pub proc_rate: u32,
    /// Endpoint generations bound into the key.
    pub input_epoch: u64,
    pub output_epoch: u64,
    pub aec: AecChoice,
    pub clock_limits: ClockLimits,
    pub reference_gap_policy: GapPolicy,
    /// Minimum time after the first capture block before frames are emitted
    /// (never shorter than the reference window the canceller needs).
    pub warmup_ms: u32,
    /// How long a capture block may wait for a lagging reference.
    pub max_reference_lag_ms: u32,
    /// Blocks a sink may hold before the stream is revoked.
    pub max_pending_blocks: usize,
    /// First `seq` of a stream (wrap tests set it near `u32::MAX`).
    pub first_seq: u32,
    /// Emit `timebase.sample` every N processor blocks.
    pub timebase_every_blocks: u64,
    /// Extra reference history kept in the ring beyond the canceller window,
    /// so normal buffer-size differences between the speaker and microphone
    /// callbacks never look like a lost reference.
    pub reference_slack_ms: u32,
}

impl Default for Config {
    fn default() -> Self {
        Config {
            device_in_rate: 48_000,
            device_out_rate: 48_000,
            proc_rate: 48_000,
            input_epoch: 1,
            output_epoch: 1,
            aec: AecChoice::replay_default(),
            clock_limits: ClockLimits::default(),
            reference_gap_policy: GapPolicy::Revoke,
            warmup_ms: 300,
            max_reference_lag_ms: 150,
            max_pending_blocks: 8,
            first_seq: 0,
            timebase_every_blocks: 50,
            reference_slack_ms: 120,
        }
    }
}

impl Config {
    pub fn validate(&self) -> Result<(), Fault> {
        let rate_ok = |r: u32| (8_000..=192_000).contains(&r);
        if !rate_ok(self.device_in_rate) || !rate_ok(self.device_out_rate) {
            return Err(Fault::Invalid("device rate out of range".into()));
        }
        if !rate_ok(self.proc_rate) || self.proc_rate % 100 != 0 {
            return Err(Fault::Invalid("proc_rate must be a multiple of 100 Hz".into()));
        }
        if self.max_pending_blocks == 0 || self.max_pending_blocks > 256 {
            return Err(Fault::Invalid("max_pending_blocks must be 1..=256".into()));
        }
        Ok(())
    }
}

/// Static facts for capability negotiation (no device is touched).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Capabilities {
    pub schema: &'static str,
    pub producer: &'static str,
    pub windows_backend: bool,
    pub aec_backends: Vec<&'static str>,
    pub proc_rates: [u32; 2],
    pub out_rate: u32,
    pub frame_samples: usize,
    pub frame_bytes: usize,
    pub events: Vec<&'static str>,
    pub live_requires_authorization: bool,
}

pub fn capabilities() -> Capabilities {
    Capabilities {
        schema: SCHEMA,
        producer: PRODUCER,
        windows_backend: cfg!(feature = "wasapi"),
        aec_backends: vec!["replay-subtractor", "unsupported"],
        proc_rates: [48_000, 44_100],
        out_rate: OUT_RATE,
        frame_samples: FRAME_SAMPLES,
        frame_bytes: FRAME_BYTES,
        events: EVENTS.to_vec(),
        live_requires_authorization: true,
    }
}

// ------------------------------------------------------------------ stats

/// Counters and high-water marks for the probe and for long-run monitoring.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Stats {
    pub streams: u64,
    pub revokes: u64,
    pub frames_out: u64,
    /// 20 ms frames processed during warm-up and deliberately not emitted.
    pub frames_warmup: u64,
    pub frames_in_flight_at_revoke: u64,
    pub render_blocks: u64,
    pub capture_blocks: u64,
    pub proc_blocks: u64,
    /// Capture blocks that had to wait for a lagging reference.
    pub held_blocks: u64,
    pub pending_high_water: usize,
    pub render_gap_fills: u64,
    pub render_gap_fill_samples: u64,
    pub sink_rejects: u64,
    pub last_frame_t_ns: Option<u64>,
    pub last_frame_seq: Option<u32>,
    pub aec: AecStats,
    pub reference: ReferenceStats,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum State {
    Idle,
    Streaming,
    Revoked,
    Stopped,
}

/// A capture block waiting for the reference to catch up.
struct PendingBlock {
    device_epoch: u64,
    first_sample: u64,
    t_ns: u64,
    rate: u32,
    channels: u16,
    pcm: Vec<f32>,
}

enum Ready {
    Yes,
    /// The reference has not reached the end of this block yet.
    Lagging,
    /// The early part of the window predates the known reference.
    HistoryMissing,
}

// -------------------------------------------------------------- frontend

/// The audio frontend. Owns the sink, the canceller, both clocks and both
/// ring buffers. `Send`, so the Windows backend moves it onto the DSP worker.
pub struct Frontend {
    cfg: Config,
    sink: Box<dyn Sink>,
    clock: Box<dyn Clock>,
    aec: Box<dyn Canceller>,
    ring: ReferenceRing,
    handle: RevokeHandle,
    secret: Secret,
    events: Option<event::EventLog>,

    proc_block: usize,
    window_len: usize,
    warmup_ns: u64,
    max_lag_ns: u64,

    // Render side (processor timeline).
    out_clock: SampleClock,
    out_res: SincResampler,
    dev_first_out: Option<u64>,
    render_next: u64,
    first_render_t: Option<u64>,
    // Output samples processed during warm-up (frames_warmup = / 480).
    warmup_samples: u64,
    // Capture side (processor timeline).
    in_clock: SampleClock,
    in_res: SincResampler,
    out24: SincResampler,
    dev_first_in: Option<u64>,
    capture_next: u64,
    out24_count: u64,
    proc_pending: Vec<f32>,
    proc_pending_first: u64,
    frame_pending: Vec<f32>,
    pending: VecDeque<PendingBlock>,
    trust_from_t: Option<u64>,
    proc_blocks: u64,
    last_report: Option<AecReport>,
    in_info: Option<ClockInfo>,
    out_info: Option<ClockInfo>,

    state: State,
    key: Option<StreamKey>,
    capture_epoch: Option<u64>,
    last_epoch: Option<u64>,
    seq: u32,
    first_sample: u64,
    last_seq: Option<u32>,
    serial: u64,
    stats: Stats,

    scratch_mono: Vec<f32>,
    scratch_res: Vec<f32>,
    scratch24: Vec<f32>,
    ref_window: Vec<f32>,
}

impl std::fmt::Debug for Frontend {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Frontend")
            .field("state", &self.state)
            .field("key", &self.key)
            .field("capture_epoch", &self.capture_epoch)
            .field("proc_rate", &self.cfg.proc_rate)
            .field("aec", &self.aec.name())
            .field("frames_out", &self.stats.frames_out)
            .finish()
    }
}

fn ns_for(samples: u64, rate: u32) -> u64 {
    (samples as u128 * 1_000_000_000u128 / rate as u128) as u64
}

fn clamp_i16(v: f32) -> i16 {
    (v.clamp(-1.0, 1.0) * i16::MAX as f32).round() as i16
}

fn mono_into(pcm: &[f32], channels: u16, out: &mut Vec<f32>) {
    if channels <= 1 {
        out.clear();
        out.extend_from_slice(pcm);
        return;
    }
    out.clear();
    out.reserve(pcm.len() / channels as usize);
    for frame in pcm.chunks_exact(channels as usize) {
        let sum: f32 = frame.iter().sum();
        out.push(sum / frame.len() as f32);
    }
}

impl Frontend {
    /// Open with the real monotonic clock.
    pub fn open(config: Config, sink: Box<dyn Sink>) -> Result<Frontend, Fault> {
        Frontend::open_with_clock(config, sink, Box::new(SystemClock))
    }

    /// Open with an explicit clock (tests and replay use [`clock::VirtualClock`]).
    pub fn open_with_clock(config: Config, sink: Box<dyn Sink>, clock: Box<dyn Clock>) -> Result<Frontend, Fault> {
        config.validate()?;
        let aec = config.aec.build(config.proc_rate);
        let proc_block = (config.proc_rate / 100) as usize;
        let history = aec.reference_history().max(4 * proc_block);
        let window_len = aec.max_delay_samples() + history + proc_block;
        // Warm-up lasts long enough for the canceller's whole window to be
        // known before the first trusted block, and never less than configured.
        let warmup_ns = ns_for((window_len + proc_block) as u64, config.proc_rate).max(config.warmup_ms as u64 * 1_000_000);
        let slack_samples = config.reference_slack_ms as usize * config.proc_rate as usize / 1_000;
        let ring_capacity = window_len + 2 * proc_block + slack_samples;
        Ok(Frontend {
            ring: ReferenceRing::new(ring_capacity, config.proc_rate).with_clock_limits(config.clock_limits),
            out_clock: SampleClock::new(config.device_out_rate, config.clock_limits),
            in_clock: SampleClock::new(config.device_in_rate, config.clock_limits),
            out_res: SincResampler::new(config.device_out_rate, config.proc_rate),
            in_res: SincResampler::new(config.device_in_rate, config.proc_rate),
            out24: SincResampler::new(config.proc_rate, OUT_RATE),
            ref_window: vec![0.0; window_len],
            proc_block,
            window_len,
            warmup_ns,
            max_lag_ns: config.max_reference_lag_ms as u64 * 1_000_000,
            cfg: config,
            sink,
            clock,
            aec,
            handle: RevokeHandle::default(),
            secret: Secret::default(),
            events: None,
            dev_first_out: None,
            render_next: 0,
            first_render_t: None,
            warmup_samples: 0,
            dev_first_in: None,
            capture_next: 0,
            out24_count: 0,
            proc_pending: Vec::with_capacity(proc_block * 2),
            proc_pending_first: 0,
            frame_pending: Vec::with_capacity(FRAME_SAMPLES * 2),
            pending: VecDeque::new(),
            trust_from_t: None,
            proc_blocks: 0,
            last_report: None,
            in_info: None,
            out_info: None,
            state: State::Idle,
            key: None,
            capture_epoch: None,
            last_epoch: None,
            seq: 0,
            first_sample: 0,
            last_seq: None,
            serial: 0,
            stats: Stats::default(),
            scratch_mono: Vec::new(),
            scratch_res: Vec::new(),
            scratch24: Vec::new(),
        })
    }

    /// Install the P4.1 event log (single writer; the frontend becomes it).
    pub fn set_event_log(&mut self, log: event::EventLog) {
        self.events = Some(log);
    }

    pub fn take_event_log(&mut self) -> Option<event::EventLog> {
        self.events.take()
    }

    /// Handle usable from any thread to withdraw the current stream.
    pub fn revoke_handle(&self) -> RevokeHandle {
        self.handle.clone()
    }

    pub fn config(&self) -> &Config {
        &self.cfg
    }

    pub fn is_streaming(&self) -> bool {
        self.state == State::Streaming
    }

    /// Current stream identity for the mainline's `identity()`.
    pub fn identity(&self) -> Option<StreamKey> {
        if self.state == State::Streaming {
            self.key
        } else {
            None
        }
    }

    /// In-process authorisation check for a key.
    pub fn authorized(&self, key: StreamKey) -> bool {
        self.state == State::Streaming && self.key == Some(key)
    }

    pub fn capture_epoch(&self) -> Option<u64> {
        if self.state == State::Streaming {
            self.capture_epoch
        } else {
            None
        }
    }

    pub fn stats(&self) -> Stats {
        Stats { reference: *self.ring.stats(), ..self.stats }
    }

    pub fn last_aec_report(&self) -> Option<AecReport> {
        self.last_report
    }

    /// Warm-up actually applied (ns).
    pub fn warmup_ns(&self) -> u64 {
        self.warmup_ns
    }

    /// Rebind endpoints and rates after a device change. Only while no
    /// stream is live: a device change under a live stream is a revoke.
    pub fn rebind(&mut self, input_epoch: u64, output_epoch: u64, input_rate: u32, output_rate: u32) -> Result<(), Fault> {
        if self.state == State::Streaming {
            return Err(Fault::Denied("cannot rebind while streaming: revoke or stop first".into()));
        }
        let probe = Config { input_epoch, output_epoch, device_in_rate: input_rate, device_out_rate: output_rate, ..self.cfg.clone() };
        probe.validate()?;
        self.cfg = probe;
        self.out_res = SincResampler::new(self.cfg.device_out_rate, self.cfg.proc_rate);
        self.in_res = SincResampler::new(self.cfg.device_in_rate, self.cfg.proc_rate);
        self.out_clock = SampleClock::new(self.cfg.device_out_rate, self.cfg.clock_limits);
        self.in_clock = SampleClock::new(self.cfg.device_in_rate, self.cfg.clock_limits);
        self.reset_render_side();
        self.reset_capture_side();
        Ok(())
    }

    fn reset_capture_side(&mut self) {
        self.in_res.reset();
        self.out24.reset();
        self.in_clock.reset();
        self.dev_first_in = None;
        self.capture_next = 0;
        self.out24_count = 0;
        self.proc_pending.clear();
        self.proc_pending_first = 0;
        self.frame_pending.clear();
        self.pending.clear();
        self.trust_from_t = None;
        self.proc_blocks = 0;
        self.warmup_samples = 0;
        self.aec.reset();
    }

    fn reset_render_side(&mut self) {
        self.ring.reset();
        self.out_res.reset();
        self.out_clock.reset();
        self.dev_first_out = None;
        self.render_next = 0;
        self.first_render_t = None;
    }

    /// Start a stream under a fresh host nonce and a strictly newer capture
    /// epoch. Never inherits credentials: previous keys stay invalid.
    pub fn start(&mut self, session_nonce: &[u8], capture_epoch: u64) -> Result<StreamKey, Fault> {
        if self.state == State::Streaming {
            return Err(Fault::Denied("already streaming: revoke or stop first".into()));
        }
        if session_nonce.len() < 16 {
            return Err(Fault::Denied("session nonce must be at least 16 bytes".into()));
        }
        if self.last_epoch.is_some_and(|last| capture_epoch <= last) {
            return Err(Fault::Denied(format!("capture_epoch {capture_epoch} is not newer than the last stream")));
        }
        if self.cfg.aec == AecChoice::Unsupported {
            return Err(Fault::Unsupported("no echo canceller bound: start refused, nothing is passed through".into()));
        }
        self.serial += 1;
        self.reset_capture_side();
        self.reset_render_side();
        let key = StreamKey::derive(&self.secret, session_nonce, self.cfg.input_epoch, self.cfg.output_epoch, capture_epoch, self.serial);
        self.key = Some(key);
        self.capture_epoch = Some(capture_epoch);
        self.last_epoch = Some(capture_epoch);
        self.seq = self.cfg.first_seq;
        self.first_sample = 0;
        self.last_seq = None;
        self.in_info = None;
        self.out_info = None;
        self.last_report = None;
        self.stats.streams += 1;
        self.state = State::Streaming;
        if let Some(log) = self.events.as_mut() {
            let now = self.clock.now_ns();
            let extra = vec![
                ("key_prefix", json::Json::Str(key.prefix())),
                ("stream_serial", json::Json::Int(self.serial as i64)),
                ("input_epoch", json::Json::Int(self.cfg.input_epoch as i64)),
                ("output_epoch", json::Json::Int(self.cfg.output_epoch as i64)),
                ("device_in_rate", json::Json::Int(self.cfg.device_in_rate as i64)),
                ("device_out_rate", json::Json::Int(self.cfg.device_out_rate as i64)),
                ("proc_rate", json::Json::Int(self.cfg.proc_rate as i64)),
                ("aec", json::Json::Str(self.aec.name().to_owned())),
                ("warmup_ns", json::Json::Int(self.warmup_ns as i64)),
                ("window_samples", json::Json::Int(self.window_len as i64)),
                ("first_seq", json::Json::Int(self.seq as i64)),
            ];
            let _ = log.emit_at(now, None, "capture.changed", Some(capture_epoch), event::Outcome::Ok, &extra);
        }
        Ok(key)
    }

    /// Withdraw the stream from outside (lock, device notification, host).
    /// Idempotent: a second call does not emit a second [`Revoke`].
    pub fn revoke(&mut self, reason: Fault) {
        if self.state == State::Streaming {
            self.revoke_internal(reason);
        }
    }

    /// Stop: revoke any live stream with [`Fault::Stopped`], release all
    /// stream state, wait for callbacks (the backend joins its worker; the
    /// core has none). Idempotent.
    pub fn stop(&mut self) -> Result<(), Fault> {
        if self.state == State::Streaming {
            self.revoke_internal(Fault::Stopped);
        }
        self.state = State::Stopped;
        self.reset_capture_side();
        self.reset_render_side();
        self.key = None;
        Ok(())
    }

    fn revoke_internal(&mut self, reason: Fault) {
        let Some(key) = self.key.take() else { return };
        let last_seq = self.last_seq.take();
        self.stats.frames_in_flight_at_revoke += (self.frame_pending.len() / FRAME_SAMPLES) as u64;
        self.state = State::Revoked;
        // Clear queues and echo state; the capture timeline restarts empty.
        self.reset_capture_side();
        self.stats.revokes += 1;
        let capture_epoch = self.capture_epoch;
        let result = reason.event_result();
        if let Some(log) = self.events.as_mut() {
            let now = self.clock.now_ns();
            let extra = vec![
                ("reason", json::Json::Str(reason.code().to_owned())),
                ("detail", json::Json::Str(reason.detail())),
                ("last_seq", last_seq.map_or(json::Json::Null, |s| json::Json::Int(s as i64))),
                ("frames_out", json::Json::Int(self.stats.frames_out as i64)),
                ("key_prefix", json::Json::Str(key.prefix())),
            ];
            let _ = log.emit_at(now, None, "capture.revoked", capture_epoch, result, &extra);
        }
        self.capture_epoch = None;
        self.sink.revoke(Revoke { key, reason, last_seq });
    }

    fn fail(&mut self, fault: Fault) -> Result<(), Fault> {
        if self.state == State::Streaming {
            self.revoke_internal(fault.clone());
        }
        Err(fault)
    }

    fn check_handle(&mut self) -> Result<(), Fault> {
        match self.handle.take() {
            Some(fault) => self.fail(fault),
            None => Ok(()),
        }
    }

    // ----------------------------------------------------------- render

    /// Speaker block (DSP worker). Validated against the bound output
    /// endpoint generation and clock, resampled to the processor rate and
    /// appended to the reference ring. Known silence is data.
    pub fn render(&mut self, block: RenderBlock) -> Result<(), Fault> {
        self.check_handle()?;
        if block.pcm.is_empty() || block.channels == 0 {
            return Err(Fault::Invalid("empty render block".into()));
        }
        let frames = (block.pcm.len() / block.channels as usize) as u32;
        if frames == 0 {
            return Err(Fault::Invalid("render block shorter than one frame".into()));
        }
        if block.rate != self.cfg.device_out_rate {
            return self.fail(Fault::DeviceChanged(format!("render rate {} ≠ bound {}", block.rate, self.cfg.device_out_rate)));
        }
        if block.device_epoch != self.cfg.output_epoch {
            return self.fail(Fault::DeviceChanged(format!("render endpoint epoch {} ≠ bound {}", block.device_epoch, self.cfg.output_epoch)));
        }
        let stamp = BlockStamp { first_sample: block.first_sample, t_ns: block.t_ns, len: frames };
        match self.out_clock.check(stamp) {
            Ok((info, continuity)) => {
                self.out_info = Some(info);
                if let Continuity::Gap { missing, gap_ns } = continuity {
                    match self.cfg.reference_gap_policy {
                        GapPolicy::Revoke => {
                            return self.fail(Fault::ReferenceLost(format!("render gap of {missing} samples ({gap_ns} ns)")));
                        }
                        GapPolicy::FillSilence => {
                            // The device played nothing for the hole: feed
                            // zeros through the resampler so the processor
                            // timeline stays continuous and *known*.
                            let gap_first = block.first_sample - missing;
                            let gap_t = self.out_clock.t_ns_of(gap_first).unwrap_or(block.t_ns.saturating_sub(gap_ns));
                            let zeros = vec![0.0f32; missing as usize];
                            self.stats.render_gap_fills += 1;
                            self.stats.render_gap_fill_samples += missing;
                            self.push_render(gap_first, gap_t, &zeros, true)?;
                        }
                    }
                }
            }
            Err(e) => return self.fail(Fault::ReferenceLost(format!("render clock: {}", e.detail()))),
        }
        mono_into(block.pcm, block.channels, &mut self.scratch_mono);
        let mono = std::mem::take(&mut self.scratch_mono);
        let known_silence = block.state == RenderState::KnownSilence;
        let pushed = self.push_render(block.first_sample, block.t_ns, &mono, known_silence);
        self.scratch_mono = mono;
        pushed?;
        self.stats.render_blocks += 1;
        self.drain_pending()
    }

    fn push_render(&mut self, device_first: u64, _t_ns: u64, mono: &[f32], known_silence: bool) -> Result<(), Fault> {
        if self.dev_first_out.is_none() {
            self.dev_first_out = Some(device_first);
        }
        let before = self.out_res.out_count();
        self.scratch_res.clear();
        self.out_res.push(mono, &mut self.scratch_res);
        let first_proc = before;
        if first_proc != self.render_next {
            return self.fail(Fault::ReferenceLost(format!("render timeline desynchronised at processor sample {first_proc}")));
        }
        let t_first = self.t_of_render_proc(first_proc);
        match self.ring.push(first_proc, t_first, &self.scratch_res, known_silence) {
            Ok(_) => {}
            Err(RingError::Gap { expected, got, missing }) => {
                return self.fail(Fault::ReferenceLost(format!("reference hole before sample {got} (expected {expected}, {missing} missing)")));
            }
            Err(RingError::Rewind { expected, got }) => {
                return self.fail(Fault::ReferenceLost(format!("reference rewound to {got} (expected {expected})")));
            }
            Err(RingError::Clock(why)) => return self.fail(Fault::ReferenceLost(format!("reference clock: {why}"))),
        }
        self.render_next += self.scratch_res.len() as u64;
        if self.first_render_t.is_none() {
            self.first_render_t = Some(t_first);
        }
        Ok(())
    }

    /// Monotonic instant of a processor-rate sample on the render timeline.
    fn t_of_render_proc(&self, proc_index: u64) -> u64 {
        let ratio = self.cfg.device_out_rate as f64 / self.cfg.proc_rate as f64;
        self.t_of_proc(&self.out_clock, self.dev_first_out, ratio, self.out_res.latency_input_samples(), proc_index)
    }

    /// Monotonic instant of a processor-rate sample on the capture timeline.
    fn t_of_capture_proc(&self, proc_index: u64) -> u64 {
        let ratio = self.cfg.device_in_rate as f64 / self.cfg.proc_rate as f64;
        self.t_of_proc(&self.in_clock, self.dev_first_in, ratio, self.in_res.latency_input_samples(), proc_index)
    }

    fn t_of_proc(&self, clock: &SampleClock, dev_first: Option<u64>, ratio: f64, latency: f64, proc_index: u64) -> u64 {
        let Some(dev_first) = dev_first else { return 0 };
        let pos = dev_first as f64 + proc_index as f64 * ratio - latency;
        clock.t_ns_of_f(pos).unwrap_or(0.0).max(0.0) as u64
    }

    // Monotonic instant of an output (24 kHz) sample on the capture timeline.
    fn t_of_out24(&self, index: u64) -> u64 {
        let ratio = self.cfg.proc_rate as f64 / OUT_RATE as f64;
        let proc_pos = index as f64 * ratio - self.out24.latency_input_samples();
        self.t_of_capture_proc_f(proc_pos)
    }

    fn t_of_capture_proc_f(&self, proc_pos: f64) -> u64 {
        let ratio = self.cfg.device_in_rate as f64 / self.cfg.proc_rate as f64;
        let Some(dev_first) = self.dev_first_in else { return 0 };
        let pos = dev_first as f64 + proc_pos * ratio - self.in_res.latency_input_samples();
        self.in_clock.t_ns_of_f(pos).unwrap_or(0.0).max(0.0) as u64
    }

    // ----------------------------------------------------------- capture

    /// Microphone block (DSP worker). Held in a bounded queue while the
    /// reference lags, then checked against the bound input endpoint
    /// generation and clock, resampled, cancelled and framed.
    pub fn capture(&mut self, block: InputBlock) -> Result<(), Fault> {
        self.check_handle()?;
        if self.state != State::Streaming {
            return Err(Fault::NotStarted);
        }
        if block.pcm.is_empty() || block.channels == 0 {
            return Err(Fault::Invalid("empty capture block".into()));
        }
        let frames = block.frames();
        if frames == 0 {
            return Err(Fault::Invalid("capture block shorter than one frame".into()));
        }
        if block.rate != self.cfg.device_in_rate {
            return self.fail(Fault::DeviceChanged(format!("capture rate {} ≠ bound {}", block.rate, self.cfg.device_in_rate)));
        }
        if block.device_epoch != self.cfg.input_epoch {
            return self.fail(Fault::DeviceChanged(format!("capture endpoint epoch {} ≠ bound {}", block.device_epoch, self.cfg.input_epoch)));
        }
        if self.trust_from_t.is_none() {
            self.trust_from_t = Some(block.t_ns.saturating_add(self.warmup_ns));
        }
        if self.pending.is_empty() {
            let end_t = block.t_ns + ns_for(frames as u64, block.rate);
            match self.reference_ready(block.t_ns, end_t) {
                Ready::Yes | Ready::HistoryMissing => return self.process_capture(block),
                Ready::Lagging => {}
            }
        }
        self.hold(block)?;
        self.drain_pending()
    }

    fn reference_ready(&self, start_t: u64, end_t: u64) -> Ready {
        let Some((known_from, known_to)) = self.ring.known_t_range() else {
            return Ready::Lagging;
        };
        if known_to < end_t {
            return Ready::Lagging;
        }
        let window_ns = ns_for((self.window_len - self.proc_block) as u64, self.cfg.proc_rate);
        if known_from > start_t.saturating_sub(window_ns) {
            return Ready::HistoryMissing;
        }
        return Ready::Yes;
    }

    fn hold(&mut self, block: InputBlock) -> Result<(), Fault> {
        if self.pending.len() >= self.cfg.max_pending_blocks {
            return self.fail(Fault::ReferenceLost(format!("reference stalled: {} capture blocks unprocessed", self.pending.len())));
        }
        self.stats.held_blocks += 1;
        self.pending.push_back(PendingBlock {
            device_epoch: block.device_epoch,
            first_sample: block.first_sample,
            t_ns: block.t_ns,
            rate: block.rate,
            channels: block.channels,
            pcm: block.pcm.to_vec(),
        });
        self.stats.pending_high_water = self.stats.pending_high_water.max(self.pending.len());
        self.check_lag()
    }

    fn check_lag(&mut self) -> Result<(), Fault> {
        if let Some(oldest) = self.pending.front() {
            let now = self.clock.now_ns();
            if now.saturating_sub(oldest.t_ns) > self.max_lag_ns {
                let waited = now.saturating_sub(oldest.t_ns);
                return self.fail(Fault::ReferenceLost(format!("reference lag {waited} ns > {} ns", self.max_lag_ns)));
            }
        }
        Ok(())
    }

    /// Advance without new audio: expires blocks that waited too long for a
    /// lagging reference. The device worker calls this on its idle tick.
    pub fn pump(&mut self) -> Result<(), Fault> {
        self.check_handle()?;
        if self.state != State::Streaming {
            return Ok(());
        }
        self.check_lag()?;
        self.drain_pending()
    }

    fn drain_pending(&mut self) -> Result<(), Fault> {
        while let Some(front) = self.pending.front() {
            let (start_t, end_t) = (front.t_ns, front.t_ns + ns_for(front.pcm.len() as u64 / front.channels as u64, front.rate));
            match self.reference_ready(start_t, end_t) {
                Ready::Yes => {}
                Ready::HistoryMissing => {
                    if end_t >= self.trust_from_t.unwrap_or(0) {
                        return self.fail(Fault::ReferenceLost("reference history before the stream is unknown".into()));
                    }
                }
                Ready::Lagging => return self.check_lag(),
            }
            let block = self.pending.pop_front().unwrap();
            let borrowed = InputBlock {
                device_epoch: block.device_epoch,
                first_sample: block.first_sample,
                t_ns: block.t_ns,
                rate: block.rate,
                channels: block.channels,
                pcm: &block.pcm,
            };
            self.process_capture(borrowed)?;
        }
        Ok(())
    }

    fn process_capture(&mut self, block: InputBlock) -> Result<(), Fault> {
        let frames = block.frames();
        let stamp = BlockStamp { first_sample: block.first_sample, t_ns: block.t_ns, len: frames };
        match self.in_clock.check(stamp) {
            Ok((info, Continuity::Continuous)) => self.in_info = Some(info),
            Ok((_, Continuity::Gap { missing, gap_ns })) => {
                return self.fail(Fault::ClockGap(format!("capture gap of {missing} samples ({gap_ns} ns)")));
            }
            Err(e) => return self.fail(Fault::ClockGap(e.detail())),
        }
        if self.dev_first_in.is_none() {
            self.dev_first_in = Some(block.first_sample);
        }
        mono_into(block.pcm, block.channels, &mut self.scratch_mono);
        let before = self.in_res.out_count();
        self.scratch_res.clear();
        self.in_res.push(&self.scratch_mono, &mut self.scratch_res);
        if before != self.capture_next {
            return self.fail(Fault::ClockGap(format!("capture timeline desynchronised at processor sample {before}")));
        }
        self.capture_next += self.scratch_res.len() as u64;
        self.stats.capture_blocks += 1;
        // Assemble 10 ms blocks with the time of each block's first sample.
        self.proc_pending.extend_from_slice(&self.scratch_res);
        let block_len = self.proc_block;
        while self.proc_pending.len() >= block_len {
            let block: Vec<f32> = self.proc_pending.drain(..block_len).collect();
            let first = self.proc_pending_first;
            self.process_proc_block(first, block)?;
            self.proc_pending_first += block_len as u64;
        }
        Ok(())
    }

    fn process_proc_block(&mut self, first: u64, mut block: Vec<f32>) -> Result<(), Fault> {
        let rate = self.cfg.proc_rate;
        let block_ns = ns_for(self.proc_block as u64, rate);
        let tb = self.t_of_capture_proc(first);
        let trusted = self.trust_from_t.is_some_and(|t| tb >= t);
        // Reference window: [tb − (D + W), tb + B) on the render timeline.
        let from_t = tb.saturating_sub(ns_for((self.window_len - self.proc_block) as u64, rate));
        let to_t = tb + block_ns;
        let coverage = self.ring.window(from_t, to_t, &mut self.ref_window);
        if coverage != Coverage::Full && trusted {
            return self.fail(Fault::ReferenceLost(format!("reference window not fully known at {tb} ns ({coverage:?})")));
        }
        let report = match self.aec.process(&mut block, &self.ref_window) {
            Ok(r) => r,
            Err(_) => return self.fail(Fault::Unsupported(format!("echo canceller '{}' refused the block", self.aec.name()))),
        };
        self.last_report = Some(report);
        self.stats.aec = self.aec.stats();
        self.proc_blocks += 1;
        self.stats.proc_blocks += 1;
        self.scratch24.clear();
        let out_before = self.out24.out_count();
        self.out24.push(&block, &mut self.scratch24);
        let _ = out_before;
        if trusted {
            self.frame_pending.extend_from_slice(&self.scratch24);
        } else {
            // Warm-up: processed (the canceller converges) but never written.
            self.warmup_samples += self.scratch24.len() as u64;
            self.stats.frames_warmup = self.warmup_samples / FRAME_SAMPLES as u64;
            self.frame_pending.clear();
        }
        self.emit_ready_frames()?;
        if self.proc_blocks % self.cfg.timebase_every_blocks == 0 {
            self.emit_timebase(tb)?;
        }
        Ok(())
    }

    fn emit_ready_frames(&mut self) -> Result<(), Fault> {
        while self.frame_pending.len() >= FRAME_SAMPLES {
            self.check_handle()?;
            let samples: Vec<f32> = self.frame_pending.drain(..FRAME_SAMPLES).collect();
            let m0 = self.out24.out_count() - (self.frame_pending.len() as u64) - FRAME_SAMPLES as u64;
            let t_ns = self.t_of_out24(m0);
            let mut pcm = [0i16; FRAME_SAMPLES];
            for (i, v) in samples.iter().enumerate() {
                pcm[i] = clamp_i16(*v);
            }
            let key = self.key.ok_or(Fault::NotStarted)?;
            let frame = Frame { key, seq: self.seq, first_sample: self.first_sample, t_ns, pcm };
            self.seq = self.seq.wrapping_add(1);
            self.first_sample += FRAME_SAMPLES as u64;
            self.last_seq = Some(frame.seq);
            self.stats.frames_out += 1;
            self.stats.last_frame_t_ns = Some(t_ns);
            self.stats.last_frame_seq = Some(frame.seq);
            if let Err(fault) = self.sink.frame(frame) {
                self.stats.sink_rejects += 1;
                return self.fail(fault);
            }
        }
        Ok(())
    }

    fn emit_timebase(&mut self, block_t_ns: u64) -> Result<(), Fault> {
        let (frames, seq, first_sample) = (self.stats.frames_out, self.seq, self.first_sample);
        let (drift_in, skew_in, err_in) = self.in_info.map_or((0, 0, 0), |i| (i.drift_ppm, i.skew_ns, i.error_ns));
        let (drift_out, skew_out, err_out) = self.out_info.map_or((0, 0, 0), |i| (i.drift_ppm, i.skew_ns, i.error_ns));
        let (known_from, known_to) = self.ring.known_t_range().unwrap_or((0, 0));
        let pending = self.pending.len();
        let high = self.stats.pending_high_water;
        let ref_stats = *self.ring.stats();
        let report = self.last_report;
        if let Some(log) = self.events.as_mut() {
            let extra = vec![
                ("block_t_ns", json::Json::Int(block_t_ns as i64)),
                ("frames_out", json::Json::Int(frames as i64)),
                ("next_seq", json::Json::Int(seq as i64)),
                ("first_sample", json::Json::Int(first_sample as i64)),
                ("drift_in_ppm", json::Json::Int(drift_in)),
                ("drift_out_ppm", json::Json::Int(drift_out)),
                ("skew_in_ns", json::Json::Int(skew_in)),
                ("skew_out_ns", json::Json::Int(skew_out)),
                ("ref_known_from_t_ns", json::Json::Int(known_from as i64)),
                ("ref_known_to_t_ns", json::Json::Int(known_to as i64)),
                ("ref_windows", json::Json::Int(ref_stats.windows as i64)),
                ("ref_windows_full", json::Json::Int(ref_stats.windows_full as i64)),
                ("pending_blocks", json::Json::Int(pending as i64)),
                ("pending_high_water", json::Json::Int(high as i64)),
                ("aec_delay_samples", report.and_then(|r| r.delay_samples).map_or(json::Json::Null, |d| json::Json::Int(d as i64))),
                ("aec_converged", json::Json::Bool(report.map_or(false, |r| r.converged))),
                ("aec_erle_mean_cb", json::Json::Int(self.aec.stats().mean_erle_cb().round() as i64)),
            ];
            let calibrated = self.clock.calibrated();
            let error_ns = calibrated.then(|| err_in.max(err_out));
            let _ = log.emit_at(self.clock.now_ns(), error_ns, "timebase.sample", self.capture_epoch, event::Outcome::Ok, &extra);
        }
        Ok(())
    }
}
