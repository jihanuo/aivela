//! The session worker thread.
//!
//! Owns the WebSocket client (`freefall-client-core`), the Windows backends
//! (`freefall-windows`), the low-level input monitor (Esc twice, takeover)
//! and the agent voice player. The UI sends [`UiCommand`]s over a channel and
//! receives [`SessionEvent`]s through a callback that marshals them onto the
//! UI event loop.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, channel};
use std::time::{Duration, Instant};

use freefall_client_core::consent;
use freefall_client_core::disclosure;
use freefall_client_core::privacy::{CaptureScope, TargetBinding, private_display};
use freefall_client_core::protocol::{BrainEvent, CommandResult, ErrorEvent, Mode, Point, SessionCreated};
use freefall_client_core::safety::{ConfirmPolicy, Decision};
use freefall_client_core::session::{Client, ClientConfig};
use freefall_client_core::transport::WsTransport;
use freefall_windows as fw;
use freefall_windows::win::{self, monitor::Monitor};
use serde_json::Value;

use crate::audio::Player;
use crate::control_bridge::{BridgeUpdate, Endpoint};

/// A task-control request the worker forwards to the Aivela bridge. The
/// bridge owns the transport; the worker only checks capability, task id and
/// revision before sending (contract section 13) and turns the bridge's
/// answer back into [`SessionEvent::TaskControl`] through
/// [`UiCommand::ControlResult`].
#[derive(Debug, Clone, PartialEq)]
pub struct ControlRequest {
    pub explicit: Option<(u64, String, u64, Value)>,
    pub task_id: String,
    pub revision: u64,
    pub op: TaskOp,
}

/// What the floating UI asked about the running task (contract section 6).
#[derive(Debug, Clone, PartialEq, serde::Serialize)]
pub enum TaskOp {
    Pause,
    Resume,
    Revise { instruction: String },
    Cancel,
}

impl TaskOp {
    /// The wire name used in `TaskControl { kind }` and the Aivela op table.
    pub fn kind(&self) -> &'static str {
        match self {
            TaskOp::Pause => "pause",
            TaskOp::Resume => "resume",
            TaskOp::Revise { .. } => "revise",
            TaskOp::Cancel => "cancel",
        }
    }

    /// Which capability a task must advertise for this op to be allowed.
    fn allowed_by(&self, c: &Capabilities) -> bool {
        match self {
            TaskOp::Pause => c.pause,
            TaskOp::Resume => c.resume,
            TaskOp::Revise { .. } => c.revise,
            TaskOp::Cancel => c.cancel,
        }
    }
}

/// What a brain can do to a running task (contract section 6.1). All false
/// until published; the Freefall brain never publishes anything but false.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, serde::Serialize)]
pub struct Capabilities {
    pub pause: bool,
    pub resume: bool,
    pub revise: bool,
    pub cancel: bool,
    pub target_tracking: bool,
}

impl Capabilities {
    pub const NONE: Capabilities = Capabilities {
        pause: false,
        resume: false,
        revise: false,
        cancel: false,
        target_tracking: false,
    };

    /// True when no task control is offered at all (Freefall's brain).
    pub fn all_false(&self) -> bool {
        *self == Capabilities::NONE
    }
}

/// One journal-backed action of an external task, for the Task Run View.
#[derive(Debug, Clone, PartialEq, serde::Serialize)]
pub struct TaskStep {
    pub action_id: String,
    pub operation: String,
    pub status: String,
    pub revision: u64,
    pub evidence: Option<Value>,
    pub updated_at: f64,
}

/// A task state published by an external brain (the Aivela bridge), the same
/// fields as [`SessionEvent::TaskState`], plus the run-view metadata from the
/// controller's `status` value (timestamps, app/mode, result summary and
/// journal steps). The bridge sends it through [`UiCommand::PublishTask`].
#[derive(Debug, Clone, PartialEq, serde::Serialize)]
pub struct ExternalTask {
    pub id: String,
    pub revision: u64,
    pub phase: String,
    pub title: String,
    pub verified_count: Option<u64>,
    pub total: Option<u64>,
    #[serde(default)]
    pub app: Option<String>,
    #[serde(default)]
    pub mode: Option<String>,
    #[serde(default)]
    pub started_at: Option<f64>,
    #[serde(default)]
    pub updated_at: Option<f64>,
    #[serde(default)]
    pub finished_at: Option<f64>,
    #[serde(default)]
    pub last_error: String,
    #[serde(default)]
    pub result_summary: String,
    #[serde(default)]
    pub steps: Vec<TaskStep>,
}

/// One overlay instruction for the annotation webview (contract section 9).
/// Coordinates inside `Upsert` are whatever the overlay already understands
/// (the v1 frame shapes with `mapping`/`origin`, or a validated annotation).
#[derive(Debug, Clone, PartialEq, serde::Serialize)]
pub enum OverlayCommand {
    /// Add or replace one annotation. Carries a `shape` for the v1 path and
    /// an `annotation_id`-style id for path 2 when the brain provides one.
    Upsert(Value),
    /// Remove one annotation by id.
    Remove(String),
    /// Drop every annotation issued with `seq <= this seq` (contract 9).
    /// `generation` scopes the clear to one controller/session generation.
    Clear { generation: u64, seq: u64 },
}

/// Everything that decides the shape of a session (a change reconnects).
#[derive(Debug, Clone, PartialEq)]
pub struct Configure {
    pub brain_url: String,
    pub owner_token: Option<String>,
    pub mode: Mode,
    pub private_app: String,
    pub drive_consent: bool,
    /// V2 structured runtime (`FREEFALL_COMPUTER_USE=structured`): the brain
    /// reads the window through its structured driver, so this client must
    /// not capture screenshots or wait for a frame before submitting a task.
    pub structured: bool,
}

#[derive(Debug)]
pub enum UiCommand {
    Bound(Value),
    CancelRecording,
    CollabStatus(String, u64, Value),
    CollabResult(u64, Value),
    Configure(Configure),
    Submit(String),
    Stop,
    Confirm {
        confirm_id: String,
        approved: bool,
    },
    ConsentAccept {
        recipients: Vec<String>,
    },
    ConsentDecline,
    Live {
        on: bool,
        provider: Option<String>,
        speak: bool,
    },
    PttStart(u64, Value),
    AudioChunk(u64, Vec<u8>),
    AudioEnd(u64),
    ListApps,
    /// A smoothed microphone level (0..1) from `audio::Mic`'s level tap. The
    /// worker throttles it to ~15 Hz and ignores duplicates before emitting
    /// [`SessionEvent::MicLevel`].
    MicLevel(f32),
    /// Ask the brain to pause/resume/revise/cancel the task; checked against
    /// the published capabilities, task id and revision first.
    TaskControl {
        task_id: String,
        revision: u64,
        op: TaskOp,
    },
    /// Silence speech (the player and the SAPI voice) without touching the
    /// task. `Stop` remains the only global stop.
    StopSpeaking,
    /// The Aivela bridge publishes the running task; `None` clears it.
    PublishTask(String, u64, Option<ExternalTask>),
    /// The Aivela bridge publishes what the controller can do; the Freefall
    /// worker publishes `Capabilities::NONE` on Configure.
    PublishCapabilities(String, u64, Capabilities),
    /// The bridge's answer to a forwarded [`ControlRequest`].
    ControlResult {
        task_id: String,
        revision: u64,
        kind: String,
        accepted: bool,
        error: Option<String>,
        phase: String,
    },
    /// A follow target from the bridge, in table/frame pixels. The worker
    /// maps it with the newest real capture mapping and emits Overlay
    /// upsert/remove; missing mapping or an invalid rect removes it.
    PublishAnnotation {
        annotation_id: String,
        update: Option<Value>,
    },
    /// V2: one trusted presentation overlay command from the structured
    /// runtime (already translated from a `watch` presentation event). Emitted
    /// as SessionEvent::Overlay after bounded validation.
    PublishPresentation(Value),
    /// V3: bounded, already-sanitized recent unified events from the Aivela
    /// bridge's EventStream poller. Forwarded to the Manager and floating
    /// snapshots; the worker keeps no copy.
    PublishEvents {
        events: Vec<Value>,
        seq: u64,
        resync_count: u64,
    },
    Shutdown,
}

#[derive(Debug, Clone, PartialEq, serde::Serialize)]
pub struct AppInfo {
    pub exe: String,
    pub title: String,
}

#[derive(Debug, Clone)]
pub enum SessionEvent {
    Voice(u64, Value),
    CollabReset(u64),
    CollabStatus(u64, Value),
    CollabResult(u64, Value),
    Status {
        phase: String,
        detail: String,
        verified: bool,
    },
    Disclosure {
        line: String,
        recipients: Vec<String>,
    },
    ConsentNeeded {
        recipients: Vec<String>,
    },
    Task {
        id: String,
        state: String,
        title: String,
        notes: Vec<String>,
    },
    Label {
        label: String,
        detail: Option<String>,
    },
    Commands {
        /// (cmd_id, line) pairs the brain asked to run.
        cmds: Vec<(String, String)>,
    },
    Result {
        cmd_id: String,
        line: Option<String>,
        ok: bool,
        error: Option<String>,
    },
    Say(String),
    Error {
        code: String,
        message: String,
    },
    Confirm {
        confirm_id: String,
        summary: String,
        countdown_s: f64,
    },
    ConfirmDone {
        confirm_id: String,
        approved: bool,
        timed_out: bool,
    },
    Live {
        on: bool,
        provider: Option<String>,
        error: Option<String>,
    },
    Transcript {
        role: String,
        text: String,
        is_final: bool,
    },
    Apps(Vec<AppInfo>),
    Stopped {
        by_user: bool,
    },
    Ptt {
        recording: bool,
        error: Option<String>,
    },
    Draw(Value),
    /// The same drawing as [`SessionEvent::Draw`], in the overlay command
    /// form UI-E consumes (contract section 9). `Draw` stays for the Manager.
    Overlay(OverlayCommand),
    /// The smoothed microphone level, 0..1, ~15 Hz, duplicates dropped.
    MicLevel(f32),
    /// Speech started or stopped. `interrupted` is true only when a `stop`
    /// cut speech that was still queued or playing.
    SpeechState {
        playing: bool,
        interrupted: bool,
    },
    /// The worker's real frame-send state: `active || live`. `scope` is the
    /// bound private app, or `None` for the whole screen.
    CaptureState {
        streaming: bool,
        scope: Option<String>,
    },
    /// The running task, from either brain. `phase` uses the contract
    /// vocabulary (controller words and Freefall `queued/active/done/stopped`
    /// are both mapped, see [`phase_of_freefall`]).
    TaskState {
        id: String,
        revision: u64,
        phase: String,
        title: String,
        verified_count: Option<u64>,
        total: Option<u64>,
        /// "aivela" for the external controller, "session" for Freefall's own
        /// task updates.
        source: String,
    },
    /// The richer Task Run View of an external task (same source as TaskState;
    /// None when there is no external task).
    TaskRun(Option<ExternalTask>),
    /// V3: recent unified events (already validated/sanitized by the bridge).
    Events {
        events: Vec<Value>,
        seq: u64,
        resync_count: u64,
    },
    /// Answer to a [`UiCommand::TaskControl`]. `accepted` means the
    /// controller was called; it does not mean the op is done.
    TaskControl {
        task_id: String,
        revision: u64,
        kind: String,
        accepted: bool,
        error: Option<String>,
        phase: String,
    },
    /// What the current brain can do to its task. All false for Freefall.
    Capabilities {
        pause: bool,
        resume: bool,
        revise: bool,
        cancel: bool,
        target_tracking: bool,
    },
    Log(String),
}

pub type Emit = Box<dyn Fn(SessionEvent) + Send + 'static>;

/// Optional callbacks the lead wires in `main.rs`.
#[derive(Default)]
pub struct SpawnHooks {
    /// Where forwarded task-control requests go (the Aivela bridge owns the
    /// receiving end). `None` means task control is refused.
    pub control: Option<Sender<ControlRequest>>,
    /// Where validated `runtime.ready`/`runtime.stopped` updates go (the
    /// Aivela bridge owns the endpoint for the current generation).
    pub runtime: Option<Sender<BridgeUpdate>>,
    /// Silences the SAPI voice for [`UiCommand::StopSpeaking`]. The speaker
    /// lives in `main.rs`, so the worker cannot reach it directly; this hook
    /// is called on the worker thread. `None` means only the PCM player is
    /// stopped.
    pub stop_voice: Option<Box<dyn Fn() + Send + 'static>>,
}

pub fn spawn(emit: Emit) -> (Sender<UiCommand>, std::thread::JoinHandle<()>) {
    spawn_with_hooks(emit, SpawnHooks::default())
}

/// As [`spawn`], with a channel for forwarded task-control requests and no
/// voice-stop hook (contract section 6.1).
pub fn spawn_with_control(
    emit: Emit,
    control: Option<Sender<ControlRequest>>,
) -> (Sender<UiCommand>, std::thread::JoinHandle<()>) {
    spawn_with_hooks(
        emit,
        SpawnHooks {
            control,
            runtime: None,
            stop_voice: None,
        },
    )
}

pub fn spawn_with_hooks(emit: Emit, hooks: SpawnHooks) -> (Sender<UiCommand>, std::thread::JoinHandle<()>) {
    spawn_with_hooks_and_consent(emit, hooks, None)
}

/// Aivela keeps its own consent record; the core default (~/.freefall) stays
/// Freefall's. `None` preserves the terminal client's behaviour.
pub fn spawn_with_hooks_and_consent(
    emit: Emit,
    hooks: SpawnHooks,
    consent_file: Option<PathBuf>,
) -> (Sender<UiCommand>, std::thread::JoinHandle<()>) {
    let (tx, rx) = channel();
    let handle = std::thread::Builder::new()
        .name("freefall-session".into())
        .spawn(move || worker(rx, emit, hooks, consent_file))
        .expect("spawn session worker");
    (tx, handle)
}

fn worker(rx: Receiver<UiCommand>, emit: Emit, hooks: SpawnHooks, consent_file: Option<PathBuf>) {
    // SAFETY: COM is initialized once on this thread for UI Automation and
    // Windows.Graphics.Capture. A failed init (already initialized) is fine.
    #[cfg(windows)]
    unsafe {
        let _ = windows::Win32::System::Com::CoInitializeEx(None, windows::Win32::System::Com::COINIT_MULTITHREADED);
    }
    let mut w = Worker::new(emit, hooks, consent_file);
    loop {
        match rx.recv_timeout(Duration::from_millis(25)) {
            Ok(UiCommand::Shutdown) => break,
            Ok(cmd) => w.on_command(cmd),
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => break,
        }
        w.tick();
    }
    w.shutdown();
}

struct Run {
    client: Client<WsTransport>,
}

const FRAME_INTERVAL: Duration = Duration::from_millis(450);
const STATE_INTERVAL: Duration = Duration::from_secs(1);
/// ~15 Hz for the microphone level (contract section 7: 10–20 Hz).
const MIC_LEVEL_INTERVAL: Duration = Duration::from_millis(66);
/// Levels closer than this are the same value for the UI (no event).
const MIC_LEVEL_EPSILON: f32 = 0.005;

/// Throttles the 50 Hz level tap to ~15 Hz and drops duplicates. Pure except
/// for the clock it is handed, so it is tested with synthetic instants.
struct LevelThrottle {
    last: Option<(Instant, f32)>,
}

impl LevelThrottle {
    fn new() -> LevelThrottle {
        LevelThrottle { last: None }
    }

    /// `Some(level)` when this level should be emitted.
    fn accept(&mut self, level: f32, now: Instant) -> Option<f32> {
        if !level.is_finite() {
            return None;
        }
        let level = level.clamp(0.0, 1.0);
        if let Some((at, _last)) = self.last
            && now.duration_since(at) < MIC_LEVEL_INTERVAL
        {
            return None;
        }
        // A repeated value at an allowed time is still a duplicate.
        if self
            .last
            .is_some_and(|(_, last)| (last - level).abs() < MIC_LEVEL_EPSILON)
        {
            self.last = Some((now, level));
            return None;
        }
        self.last = Some((now, level));
        Some(level)
    }

    fn reset(&mut self) {
        self.last = None;
    }
}

/// The player's `playing` transitions, shared with the worker. The player
/// listener runs on the worker thread (from `push_pcm`/`stop`), so a plain
/// flag set plus a dirty bit is enough; the worker drains it in `tick`.
#[derive(Default)]
struct SpeechTap {
    playing: AtomicBool,
    interrupted: AtomicBool,
    dirty: AtomicBool,
}

impl SpeechTap {
    /// Build the detailed `Player::set_speech_listener` callback for this
    /// tap: natural queue drain is Completed, a cut `stop()` is Stopped.
    fn listener(self: &Arc<Self>) -> crate::audio::UpdateListener {
        let tap = self.clone();
        Box::new(move |update: crate::audio::SpeechUpdate| {
            match update {
                crate::audio::SpeechUpdate::Playing => {
                    tap.playing.store(true, Ordering::Relaxed);
                    tap.interrupted.store(false, Ordering::Relaxed);
                }
                crate::audio::SpeechUpdate::Completed => {
                    tap.playing.store(false, Ordering::Relaxed);
                    tap.interrupted.store(false, Ordering::Relaxed);
                }
                crate::audio::SpeechUpdate::Stopped => {
                    tap.playing.store(false, Ordering::Relaxed);
                    tap.interrupted.store(true, Ordering::Relaxed);
                }
            }
            tap.dirty.store(true, Ordering::Relaxed);
        })
    }

    /// `Some((playing, interrupted))` when something changed; clears `dirty`.
    fn take(&self) -> Option<(bool, bool)> {
        if !self.dirty.swap(false, Ordering::Relaxed) {
            return None;
        }
        Some((
            self.playing.load(Ordering::Relaxed),
            self.interrupted.load(Ordering::Relaxed),
        ))
    }
}

struct Worker {
    emit: Emit,
    cfg: Option<Configure>,
    run: Option<Run>,
    gate: consent::Gate,
    recipients: Vec<String>,
    /// Text submitted before consent was asked for; sent once accepted.
    pending_text: Option<String>,
    pending_action: Option<Value>,
    collab_epoch: u64,
    runtime_origin: Option<String>,
    active: bool,
    live: bool,
    live_pending: Option<Instant>,
    ptt: bool,
    voice_caps: Value,
    recording_epoch: u64,
    voice_turn: Option<Value>,
    has_audio: bool,
    observed_hold: bool,
    hold_ack: bool,
    finish_pending: bool,
    pending_pcm: std::collections::VecDeque<Vec<u8>>,
    muted_reply: bool,
    last_frame: Instant,
    last_state: Instant,
    last_capture_error: Option<Instant>,
    seen_results: usize,
    cmd_lines: HashMap<String, String>,
    confirms: Vec<(String, Instant)>,
    player: Option<Player>,
    player_failed: bool,
    /// Last emitted capture state: `(streaming, scope)`.
    capture: Option<(bool, Option<String>)>,
    mic_level: LevelThrottle,
    speech: Arc<SpeechTap>,
    /// What the current brain can do to a task; all false by default and for
    /// Freefall (published on every Configure).
    capabilities: Capabilities,
    /// The last task an external brain published: `(id, revision)`. Task
    /// control is only accepted for exactly this task and revision.
    external_task: Option<(String, u64)>,
    /// The last phase seen for the task, echoed in refused TaskControl
    /// answers so the UI never blanks its phase.
    task_phase: String,
    /// Where forwarded control requests go (the Aivela bridge).
    control: Option<Sender<ControlRequest>>,
    /// Where validated runtime endpoints/updates go (the Aivela bridge).
    runtime: Option<Sender<BridgeUpdate>>,
    /// The brain session id from `session.created`, checked against
    /// `runtime.ready.control.origin`.
    session_id: Option<String>,
    /// Highest accepted runtime generation for this brain connection.
    runtime_generation: u64,
    /// Silences the SAPI voice for `StopSpeaking` (owned by `main.rs`).
    stop_voice: Option<Box<dyn Fn() + Send + 'static>>,
    /// Monotonic sequence for overlay commands from this worker.
    overlay_seq: u64,
    /// Structured mode: coalesced WinEvent marks of the bound target app,
    /// forwarded to the brain as a pid-only `window.dirty` hint. Started only
    /// for an explicit target app; dropped with the connection.
    window_dirty: Option<(fw::events::WinEvents, Arc<fw::events::PendingRefresh>, u32)>,
}

impl Worker {
    fn new(emit: Emit, hooks: SpawnHooks, consent_file: Option<PathBuf>) -> Worker {
        // Aivela keeps its own consent record; the core default (~/.freefall)
        // stays Freefall's. `None` preserves the terminal client's behavior.
        let consent = consent_file.or_else(consent::default_path);
        Worker {
            emit,
            cfg: None,
            run: None,
            gate: consent::Gate::new(consent, false, Box::new(|_| None)),
            recipients: Vec::new(),
            pending_text: None,
            pending_action: None,
            collab_epoch: 0,
            runtime_origin: None,
            active: false,
            live: false,
            live_pending: None,
            ptt: false,
            voice_caps: Value::Null,
            recording_epoch: 0,
            voice_turn: None,
            has_audio: false,
            observed_hold: false,
            hold_ack: false,
            finish_pending: false,
            pending_pcm: Default::default(),
            muted_reply: false,
            last_frame: Instant::now(),
            last_state: Instant::now(),
            last_capture_error: None,
            seen_results: 0,
            cmd_lines: HashMap::new(),
            confirms: Vec::new(),
            player: None,
            player_failed: false,
            capture: None,
            mic_level: LevelThrottle::new(),
            speech: Arc::new(SpeechTap::default()),
            capabilities: Capabilities::NONE,
            external_task: None,
            task_phase: "unknown".into(),
            control: hooks.control,
            runtime: hooks.runtime,
            session_id: None,
            runtime_generation: 0,
            stop_voice: hooks.stop_voice,
            overlay_seq: 0,
            window_dirty: None,
        }
    }

    fn emit(&self, ev: SessionEvent) {
        (self.emit)(ev);
    }

    fn status(&self, phase: &str, detail: &str) {
        // Configure only selects an endpoint. The client authenticates it
        // lazily, on session.create, before installing a live Run.
        let verified = self.run.is_some() && self.cfg.as_ref().is_some_and(|c| c.owner_token.is_some());
        self.emit(SessionEvent::Status {
            phase: phase.into(),
            detail: detail.into(),
            verified,
        });
    }

    /// Publish what the current brain can do; the UI disables buttons for
    /// every false capability. Always emitted (even when unchanged) so a UI
    /// built before the Configure still learns the state.
    fn publish_capabilities(&mut self, c: Capabilities) {
        self.capabilities = c;
        self.emit(SessionEvent::Capabilities {
            pause: c.pause,
            resume: c.resume,
            revise: c.revise,
            cancel: c.cancel,
            target_tracking: c.target_tracking,
        });
    }

    /// Streaming is exactly the worker's own frame-send condition
    /// (`active || live`), which is what actually drives `capture_once`.
    /// The scope is the bound private app, or `None` for the full screen; the
    /// UI turns that into its own label.
    fn structured(&self) -> bool {
        self.cfg.as_ref().is_some_and(|c| c.structured)
    }

    fn sync_capture(&mut self) {
        // Structured tasks use the JSON driver only: no screen frames are
        // captured or streamed, so the UI never shows a capture indicator.
        let streaming = (self.active || self.live) && !self.structured();
        let scope = self
            .cfg
            .as_ref()
            .map(|c| c.private_app.trim())
            .filter(|s| !s.is_empty())
            .map(str::to_string);
        if self.capture == Some((streaming, scope.clone())) {
            return;
        }
        self.capture = Some((streaming, scope.clone()));
        self.emit(SessionEvent::CaptureState { streaming, scope });
    }

    /// A task-control command from the floating UI. The worker is the one
    /// place that checks the capability, the task id and the revision
    /// (contract section 13), then forwards to the bridge.
    fn on_task_control(&mut self, task_id: String, revision: u64, op: TaskOp) {
        let kind = op.kind();
        let refuse = |w: &mut Worker, error: &str| {
            w.emit(SessionEvent::TaskControl {
                task_id: task_id.clone(),
                revision,
                kind: kind.to_string(),
                accepted: false,
                error: Some(error.to_string()),
                phase: w.task_phase.clone(),
            });
        };
        if !op.allowed_by(&self.capabilities) {
            refuse(self, "not supported");
            return;
        }
        let matches = matches!(self.external_task.as_ref(), Some((id, rev)) if id == &task_id && *rev == revision);
        if !matches {
            refuse(self, "task changed");
            return;
        }
        let Some(control) = &self.control else {
            refuse(self, "not supported");
            return;
        };
        // Forwarded: the bridge answers through `UiCommand::ControlResult`,
        // and that answer (not this forward) becomes the TaskControl event.
        let request = ControlRequest {
            explicit: None,
            task_id: task_id.clone(),
            revision,
            op,
        };
        if control.send(request).is_err() {
            refuse(self, "not supported");
        }
    }

    /// Stop speaking only: the player and the SAPI voice. The task and the
    /// session keep running (the Aivela `stop_speaking` op, contract 11).
    fn stop_speaking(&mut self) {
        self.muted_reply = true;
        let mut interrupted = false;
        if let Some(p) = &self.player {
            p.stop();
            interrupted = p.last_stop_was_interrupt();
        }
        if let Some(stop) = &self.stop_voice {
            stop();
        }
        // The player listener (if wired) marks the tap; report the
        // transition here as well so a stop that found the queue empty does
        // not leave the UI guessing.
        self.speech.dirty.store(false, Ordering::Relaxed);
        self.emit(SessionEvent::SpeechState {
            playing: false,
            interrupted,
        });
    }

    fn notify_bound(&self, v: &Value, status: &str, reason: &str) {
        let epoch = v["session_generation"].as_u64().unwrap_or(0);
        self.emit(SessionEvent::CollabResult(
            epoch,
            crate::collaboration::outcome(v, status, reason),
        ));
    }

    fn invalidate_bound(&mut self) {
        if self.structured() {
            self.live_off();
        }
        self.cancel_recording();
        self.voice_caps = Value::Null;
        self.observed_hold = false;
        self.pending_text = None;
        self.pending_action = None;
        self.runtime_origin = None;
        self.collab_epoch += 1;
        self.emit(SessionEvent::CollabReset(self.collab_epoch));
    }

    fn bound_action(&mut self, v: Value) {
        use crate::collaboration::field;
        let Some(origin) = self
            .runtime_origin
            .clone()
            .filter(|_| v["session_generation"].as_u64() == Some(self.collab_epoch))
        else {
            self.notify_bound(&v, "rejected", "Session changed");
            return;
        };
        let cmd = field(&v, "cmd");
        if cmd == "enqueue" || cmd == "revise" {
            if !self
                .cfg
                .as_ref()
                .is_some_and(|cfg| cfg.private_app == field(&v, "scope") && cfg.mode.as_str() == field(&v, "mode"))
            {
                self.notify_bound(&v, "rejected", "Scope changed");
                return;
            }
        }
        if cmd == "enqueue" {
            if self.pending_text.is_some() || self.pending_action.is_some() {
                self.notify_bound(&v, "rejected", "Another request awaits consent");
                return;
            }
            if !self.gate.pending(&self.recipients).is_empty() {
                self.pending_action = Some(v);
                self.emit(SessionEvent::ConsentNeeded {
                    recipients: self.recipients.clone(),
                });
                return;
            }
            let Some(run) = self.run.as_mut() else {
                self.notify_bound(&v, "rejected", "Disconnected");
                return;
            };
            match run.client.send_explicit_task(
                field(&v, "text"),
                field(&v, "command_id"),
                field(&v, "scope"),
                field(&v, "mode"),
                v["replay"] == true,
            ) {
                Ok(()) => self.notify_bound(&v, "sending", ""),
                Err(_) => self.notify_bound(&v, "unknown", "Delivery unconfirmed"),
            }
            return;
        }
        let id = field(&v, "task_id");
        let rev = v["revision"].as_u64().unwrap_or_default();
        let op = match cmd {
            "revise" => TaskOp::Revise {
                instruction: field(&v, "instruction").into(),
            },
            "pause" => TaskOp::Pause,
            "resume" => TaskOp::Resume,
            "cancel" => TaskOp::Cancel,
            "queue_clear" | "queue_remove" | "queue_resume" => TaskOp::Pause, // queue routing is by envelope
            _ => {
                self.notify_bound(&v, "rejected", "Unsupported action");
                return;
            }
        };
        if !cmd.starts_with("queue_")
            && (!op.allowed_by(&self.capabilities) || !matches!(&self.external_task,Some((t,r)) if t==id && *r==rev))
        {
            self.notify_bound(&v, "rejected", "Task changed");
            return;
        }
        let request = ControlRequest {
            task_id: id.into(),
            revision: rev,
            op,
            explicit: Some((self.collab_epoch, origin, self.runtime_generation, v.clone())),
        };
        if !self.control.as_ref().is_some_and(|tx| tx.send(request).is_ok()) {
            self.notify_bound(&v, "rejected", "Control channel unavailable");
        }
    }

    fn recipients_ready(&mut self) -> bool {
        if !self.gate.pending(&self.recipients).is_empty() {
            self.emit(SessionEvent::ConsentNeeded {
                recipients: self.recipients.clone(),
            });
            return false;
        }
        true
    }
    fn start_recording(&mut self, data: Value) -> Result<(), &'static str> {
        if self.live
            || self.ptt
            || self.voice_turn.is_some()
            || self.pending_action.is_some()
            || self.pending_text.is_some()
        {
            return Err("recording_busy");
        }
        self.ensure_client().map_err(|_| "connection_lost")?;
        if !self.recipients_ready() {
            return Err("consent_required");
        }
        let bound = data.is_object();
        if (self.active || self.structured() && self.voice_caps["bound_ptt_v1"] == true) && !bound {
            return Err("voice_unavailable");
        }
        if bound {
            let task = self.external_task.as_ref().filter(|_| self.active);
            let same = if let Some((id, revision)) = task {
                data["task_id"] == id.as_str() && data["revision"].as_u64() == Some(*revision)
            } else {
                data["task_id"].is_null() && data["revision"].is_null() && data["intent"] == "enqueue"
            };
            if !same
                || self.runtime_origin.is_none()
                || self.voice_caps["bound_ptt_v1"] != true
                || self.voice_caps["write_hold_v1"] != true
                || data["session_generation"].as_u64() != Some(self.collab_epoch)
            {
                return Err("binding_changed");
            }
            self.clear_confirms();
            self.run
                .as_mut()
                .ok_or("connection_lost")?
                .client
                .start_bound_audio(data.clone())
                .map_err(|_| "binding_failed")?;
            self.voice_turn = Some(data);
        }
        self.stop_speaking();
        self.ptt = true;
        self.has_audio = false;
        self.hold_ack = !bound;
        self.pending_pcm.clear();
        self.finish_pending = false;
        Ok(())
    }
    /// Keep PCM local until the current turn owns the write hold. The buffer
    /// is capped at two seconds; cancellation discards it without an end.
    fn flush_recording(&mut self) -> Result<(), &'static str> {
        if !self.hold_ack {
            return Ok(());
        }
        let Some(run) = self.run.as_mut() else {
            return Err("connection_lost");
        };
        for _ in 0..4 {
            let Some(frame) = self.pending_pcm.pop_front() else {
                break;
            };
            run.client.send_audio(&frame).map_err(|_| "audio_send_failed")?;
        }
        if self.finish_pending && self.pending_pcm.is_empty() {
            self.finish_pending = false;
            if let Some(turn) = &self.voice_turn {
                run.client
                    .finish_bound_audio(crate::collaboration::field(turn, "utterance_id"), false)
            } else {
                run.client.send_audio_end(cursor_pos())
            }
            .map_err(|_| "audio_end_failed")?;
        }
        Ok(())
    }
    fn cancel_recording(&mut self) {
        self.pending_pcm.clear();
        self.finish_pending = false;
        self.hold_ack = false;

        let turn = self.voice_turn.take();
        if !self.ptt && turn.is_none() {
            return;
        }
        self.ptt = false;
        if let Some(run) = self.run.as_mut() {
            if let Some(t) = turn {
                let _ = run
                    .client
                    .finish_bound_audio(crate::collaboration::field(&t, "utterance_id"), true);
            } else {
                let _ = run.client.cancel_audio();
            }
        }
        self.emit(SessionEvent::Ptt {
            recording: false,
            error: None,
        });
    }
    fn voice_error(&mut self, reason: &str) {
        self.cancel_recording();
        self.emit(SessionEvent::Ptt {
            recording: false,
            error: Some(reason.to_owned()),
        });
    }

    fn on_command(&mut self, cmd: UiCommand) {
        match cmd {
            UiCommand::Bound(v) => self.bound_action(v),
            UiCommand::CollabStatus(origin, generation, data) => {
                if self.runtime_origin.as_deref() == Some(&origin) && self.runtime_generation == generation {
                    self.voice_caps = data["capabilities"].clone();
                    if self.voice_turn.is_some()
                        && (self.voice_caps["bound_ptt_v1"] != true || self.voice_caps["write_hold_v1"] != true)
                    {
                        self.voice_error("connection_lost");
                    }
                    if let Some(reasons) = data["pause_reasons"].as_array() {
                        if !reasons.is_empty() {
                            self.observed_hold = true;
                        } else if self.observed_hold
                            && data["writer_in_flight"] == false
                            && data["dispatch_blocked"] == false
                            && self.voice_turn.is_none()
                        {
                            self.observed_hold = false;
                            if let Some(run) = self.run.as_mut() {
                                run.client.release_fence();
                            }
                        }
                    }
                    self.emit(SessionEvent::CollabStatus(self.collab_epoch, data));
                }
            }
            UiCommand::CollabResult(epoch, row) => {
                if self.collab_epoch == epoch {
                    self.emit(SessionEvent::CollabResult(epoch, row))
                }
            }
            UiCommand::CancelRecording => self.cancel_recording(),
            UiCommand::Shutdown => {}
            UiCommand::Configure(cfg) => {
                if self.cfg.as_ref() != Some(&cfg) {
                    let had_run = self.run.is_some();
                    self.runtime_stopped(None);
                    self.run = None;
                    self.window_dirty = None;
                    self.cfg = Some(cfg);
                    self.active = false;
                    self.live = false;
                    self.ptt = false;
                    self.seen_results = 0;
                    self.cmd_lines.clear();
                    self.clear_confirms();
                    // A new Configure is a new brain: every capability is
                    // disabled until an external bridge publishes otherwise
                    // (contract 6.1). A restarted brain starts its runtime
                    // generation count over, so this connection's counter
                    // resets too.
                    self.session_id = None;
                    self.runtime_generation = 0;
                    self.publish_capabilities(Capabilities::NONE);
                    self.external_task = None;
                    self.task_phase = "unknown".into();
                    self.mic_level.reset();
                    self.capture = None;
                    self.sync_capture();
                    if had_run {
                        self.status(
                            "waiting",
                            "Settings changed: the session reconnects on the next request",
                        );
                    } else {
                        self.status("waiting", "Ready");
                    }
                }
            }
            UiCommand::Submit(text) => {
                self.muted_reply = false;
                if self.pending_text.is_some() || self.pending_action.is_some() {
                    self.status("waiting", "Another request awaits consent");
                    return;
                }
                let text = text.trim().to_string();
                if text.is_empty() {
                    return;
                }
                if let Err(e) = self.ensure_client() {
                    self.emit(SessionEvent::Error {
                        code: "brain".into(),
                        message: e,
                    });
                    self.status("error", "Cannot reach the brain");
                    return;
                }
                let pending = self.gate.pending(&self.recipients);
                if !pending.is_empty() {
                    self.pending_text = Some(text);
                    self.emit(SessionEvent::ConsentNeeded {
                        recipients: self.recipients.clone(),
                    });
                    return;
                }
                self.proceed_send(text);
            }
            UiCommand::ConsentAccept { recipients } => {
                if recipients != self.recipients {
                    self.on_command(UiCommand::ConsentDecline);
                    return;
                }
                let _ = self.gate.accept(&recipients);
                if !self.gate.pending(&self.recipients).is_empty() {
                    self.on_command(UiCommand::ConsentDecline);
                    return;
                }
                if let Some(action) = self.pending_action.take() {
                    self.bound_action(action);
                    return;
                }
                if let Some(text) = self.pending_text.take() {
                    if let Err(e) = self.ensure_client() {
                        self.emit(SessionEvent::Error {
                            code: "brain".into(),
                            message: e,
                        });
                        return;
                    }
                    self.proceed_send(text);
                }
            }
            UiCommand::ConsentDecline => {
                if let Some(v) = self.pending_action.take() {
                    self.notify_bound(&v, "rejected", "Consent declined");
                }
                self.pending_text = None;
                self.status("waiting", "Nothing was sent: you did not accept");
            }
            UiCommand::Confirm { confirm_id, approved } => {
                let mut sent = None;
                let mut log = None;
                if let Some(run) = self.run.as_mut() {
                    match run.client.answer_confirm(&confirm_id, approved) {
                        Ok(()) => sent = Some(approved && !run.client.stopped()),
                        Err(e) => log = Some(e),
                    }
                }
                if let Some(e) = log {
                    self.emit(SessionEvent::Log(e));
                }
                self.confirms.retain(|(id, _)| id != &confirm_id);
                if let Some(approved) = sent {
                    self.emit(SessionEvent::ConfirmDone {
                        confirm_id,
                        approved,
                        timed_out: false,
                    });
                }
            }
            UiCommand::Stop => self.stop_all(true),
            UiCommand::Live { on, provider, speak } => {
                if on {
                    let bound = self.structured();
                    let available = self.voice_caps["bound_live_available"] == true && self.collab_epoch > 0;
                    if self.live {
                        return;
                    }
                    if self.ptt || self.voice_turn.is_some() || (if bound { !available } else { self.active }) {
                        self.emit(SessionEvent::Live {
                            on: false,
                            provider: None,
                            error: Some("live_unavailable".into()),
                        });
                        return;
                    }
                    self.muted_reply = false;
                    if let Err(e) = self.ensure_client() {
                        self.emit(SessionEvent::Live {
                            on: false, provider: None, error: Some("connection_lost".into()),
                        });
                        self.emit(SessionEvent::Error {
                            code: "brain".into(),
                            message: e,
                        });
                        return;
                    }
                    if !self.recipients_ready() {
                        self.emit(SessionEvent::Live {
                            on: false,
                            provider: None,
                            error: Some("consent_required".into()),
                        });
                        return;
                    }
                    if let Some(run) = self.run.as_mut() {
                        let provider = if bound {
                            Some(format!("aivela-local:{}", self.collab_epoch))
                        } else {
                            provider
                        };
                        match run.client.send_live_start(provider.as_deref(), speak && !bound) {
                            Ok(()) => {
                                self.live = true;
                                self.last_frame = Instant::now() - FRAME_INTERVAL;
                                self.live_pending = bound.then(Instant::now);
                                if !bound {
                                    (self.emit)(SessionEvent::Live { on: true, provider, error: None });
                                }
                            }
                            Err(e) => {
                                (self.emit)(SessionEvent::Live {
                                    on: false, provider: None, error: Some("connection_lost".into()),
                                });
                                (self.emit)(SessionEvent::Error {
                                    code: "live".into(),
                                    message: e,
                                });
                            }
                        }
                    }
                } else {
                    self.live_off();
                }
            }
            UiCommand::PttStart(epoch, data) => {
                self.recording_epoch = epoch;
                if let Err(e) = self.start_recording(data) {
                    self.voice_error(e);
                }
            }
            UiCommand::AudioChunk(epoch, bytes) => {
                if !(self.live && self.live_pending.is_none() && epoch == u64::MAX
                    || self.ptt && epoch == self.recording_epoch) {
                    return;
                }
                if self.live {
                    if let Some(run) = self.run.as_mut()
                        && run.client.send_audio(&bytes).is_err()
                    {
                        self.live_off();
                    }
                    return;
                }
                if self.pending_pcm.len() >= 100 {
                    self.voice_error("hold_timeout");
                    return;
                }
                self.pending_pcm.push_back(bytes);
                if self.ptt && !self.has_audio {
                    self.has_audio = true;
                    self.emit(SessionEvent::Ptt {
                        recording: true,
                        error: None,
                    });
                }
            }
            UiCommand::AudioEnd(epoch) => {
                if !self.ptt || epoch != self.recording_epoch {
                    return;
                }
                if !self.has_audio {
                    self.voice_error("no_audio");
                    return;
                }
                self.ptt = false;
                self.finish_pending = true;
                self.emit(SessionEvent::Ptt {
                    recording: false,
                    error: None,
                });
            }
            UiCommand::ListApps => {
                self.emit(SessionEvent::Apps(list_apps()));
            }
            UiCommand::MicLevel(level) => {
                if let Some(level) = self.mic_level.accept(level, Instant::now()) {
                    self.emit(SessionEvent::MicLevel(level));
                }
            }
            UiCommand::TaskControl { task_id, revision, op } => self.on_task_control(task_id, revision, op),
            UiCommand::StopSpeaking => self.stop_speaking(),
            UiCommand::PublishTask(origin, generation, task) => {
                if self.runtime_origin.as_deref() != Some(&origin) || self.runtime_generation != generation {
                    return;
                }
                match task {
                    Some(t) => {
                        self.emit(SessionEvent::TaskRun(Some(t.clone())));
                        let terminal = matches!(
                            t.phase.as_str(),
                            "done" | "completed" | "failed" | "cancelled" | "canceled" | "stopped" | "aborted"
                        );
                        let was_active = self.active;
                        self.external_task = Some((t.id.clone(), t.revision));
                        self.task_phase = t.phase.clone();
                        // An external task controls whether frames stream:
                        // running tasks capture, terminal ones stop capture.
                        self.active = !terminal;
                        if terminal && was_active {
                            let detail = match t.phase.as_str() {
                                "done" | "completed" => "Done",
                                "failed" => "Failed",
                                _ => "Stopped",
                            };
                            self.status("waiting", detail);
                        } else if !terminal && !was_active {
                            self.status("busy", "Working…");
                        }
                        self.emit(SessionEvent::TaskState {
                            id: t.id,
                            revision: t.revision,
                            phase: t.phase,
                            title: t.title,
                            verified_count: t.verified_count,
                            total: t.total,
                            source: "aivela".into(),
                        });
                    }
                    None => {
                        // No task: forget the id so a stale control cannot
                        // match a newly published one. If the last live task
                        // vanished without a terminal phase, tell the UI it
                        // is unknown instead of leaving a stale view.
                        self.emit(SessionEvent::TaskRun(None));
                        let previous = self.external_task.take();
                        let was_live = self.external_task.is_none()
                            && !matches!(
                                self.task_phase.as_str(),
                                "done"
                                    | "completed"
                                    | "failed"
                                    | "cancelled"
                                    | "canceled"
                                    | "stopped"
                                    | "aborted"
                                    | "unknown"
                            );
                        if let Some((id, revision)) = previous
                            && was_live
                        {
                            self.task_phase = "unknown".into();
                            self.emit(SessionEvent::TaskState {
                                id,
                                revision,
                                phase: "unknown".into(),
                                title: String::new(),
                                verified_count: None,
                                total: None,
                                source: "aivela".into(),
                            });
                        }
                    }
                }
            }
            UiCommand::PublishAnnotation { annotation_id, update } => self.publish_annotation(annotation_id, update),
            UiCommand::PublishPresentation(value) => self.publish_presentation(value),
            UiCommand::PublishEvents {
                events,
                seq,
                resync_count,
            } => {
                self.emit(SessionEvent::Events {
                    events,
                    seq,
                    resync_count,
                });
            }
            UiCommand::PublishCapabilities(origin, generation, c) => {
                if self.runtime_origin.as_deref() == Some(&origin) && self.runtime_generation == generation {
                    self.publish_capabilities(c);
                }
            }
            UiCommand::ControlResult {
                task_id,
                revision,
                kind,
                accepted,
                error,
                phase,
            } => {
                if matches!(self.external_task.as_ref(), Some((id, rev)) if id == &task_id && *rev == revision) {
                    self.task_phase = phase.clone();
                }
                self.emit(SessionEvent::TaskControl {
                    task_id,
                    revision,
                    kind,
                    accepted,
                    error,
                    phase,
                });
            }
        }
    }

    /// Connect and open the session if not already open and alive.
    fn ensure_client(&mut self) -> Result<(), String> {
        if let Some(run) = &self.run {
            if !run.client.stopped() {
                return Ok(());
            }
        }
        self.run = None;
        self.seen_results = 0;
        self.cmd_lines.clear();
        let cfg = self.cfg.clone().ok_or("Aivela is not configured yet")?;
        let mode = cfg.mode;
        let target: Option<TargetBinding> = if cfg.private_app.trim().is_empty() {
            None
        } else {
            Some(
                win::find_target(cfg.private_app.trim())
                    .map_err(|e| format!("Cannot bind to {}: {e}", cfg.private_app.trim()))?,
            )
        };
        let backends = win::backends(target, mode == Mode::Background)?;
        let displays = backends.capture.displays();
        if displays.is_empty() {
            return Err("no display found".into());
        }
        let target_pid = target.map(|t| t.pid);
        let scope = match target {
            Some(t) => {
                let display = if displays.len() == 1 {
                    displays[0].id
                } else {
                    private_display(t, &displays, &backends.capture.windows()).ok_or_else(|| {
                        format!(
                            "No visible window of {:?} on any display. Bring it on screen and try again.",
                            cfg.private_app
                        )
                    })?
                };
                CaptureScope::Private {
                    display,
                    binding: t,
                    name: cfg.private_app.clone(),
                }
            }
            None => {
                let display = displays
                    .iter()
                    .find(|d| d.id == 1)
                    .map(|d| d.id)
                    .unwrap_or(displays[0].id);
                CaptureScope::FullScreen { display }
            }
        };
        let mut client_cfg = ClientConfig::new(fw::CLIENT_NAME);
        client_cfg.owner_token = cfg.owner_token.clone();
        client_cfg.mode = mode;
        client_cfg.scope = scope;
        client_cfg.drive_consent = mode == Mode::Drive && cfg.drive_consent;
        // AUI: the app has a confirmation card; confirmations never approve
        // themselves (only the user's click answers one).
        client_cfg.confirm = ConfirmPolicy::Ask;
        client_cfg.extra_capabilities = vec!["voice.out".into(), "live".into()];

        let transport = WsTransport::connect(&cfg.brain_url, Duration::from_secs(5))
            .map_err(|e| format!("cannot reach the brain: {e}"))?;
        let monitor = Monitor::start()?;
        let mut client = Client::new(client_cfg, transport, backends);
        client.set_user_monitor(Box::new(move || monitor.drain()));
        client.set_opener(Box::new(open_with_shell));
        let created = client.start(Duration::from_secs(5))?;
        self.on_created(&created, &cfg);
        self.run = Some(Run { client });
        // V2-R1 R2: in structured mode forward coalesced WinEvent marks for the
        // bound target app as a pid-only dirty hint. The Python refresh
        // coordinator marks subscribed windows dirty and coalesces the burst.
        #[cfg(windows)]
        if self.structured()
            && let Some(pid) = target_pid
        {
            let pending = Arc::new(fw::events::PendingRefresh::new());
            match fw::events::WinEvents::start_for_pid(pid, Arc::clone(&pending)) {
                Ok(events) => self.window_dirty = Some((events, pending, pid)),
                Err(e) => (self.emit)(SessionEvent::Log(format!("window dirty hints: {e}"))),
            }
        }
        let _ = target_pid;
        Ok(())
    }

    fn on_created(&mut self, created: &SessionCreated, cfg: &Configure) {
        self.session_id = Some(created.session.clone());
        let line = disclosure::line(created, &disclosure::env_base_url);
        let mut recipients = disclosure::recipients(created, &disclosure::env_base_url);
        if let Some(remote) = disclosure::brain_recipient(&cfg.brain_url) {
            recipients.push(remote);
        }
        self.recipients = recipients.clone();
        self.emit(SessionEvent::Disclosure { line, recipients });
        let detail = match (&created.provider, &created.stt) {
            (Some(p), Some(s)) => format!("{p} · speech {s}"),
            (Some(p), None) => p.clone(),
            _ => "Connected".into(),
        };
        let verified = cfg.owner_token.is_some();
        self.emit(SessionEvent::Status {
            phase: "waiting".into(),
            detail,
            verified,
        });
    }

    fn proceed_send(&mut self, text: String) {
        let mut outcome: Result<(), String> = Ok(());
        let mut no_frame = false;
        let structured = self.structured();
        if let Some(run) = self.run.as_mut() {
            if !structured {
                match run.client.capture_once() {
                    Ok(true) => {}
                    Ok(false) => no_frame = true,
                    Err(e) => outcome = Err(e),
                }
            }
            if outcome.is_ok()
                && let Err(e) = run.client.send_text(&text)
            {
                outcome = Err(e);
            }
        }
        if no_frame {
            self.emit(SessionEvent::Log("first capture sent no frame".into()));
        }
        match outcome {
            Ok(()) => {
                self.active = true;
                self.last_frame = Instant::now();
                self.status("busy", "Working…");
            }
            Err(e) => self.emit(SessionEvent::Error {
                code: "capture".into(),
                message: e,
            }),
        }
    }

    fn live_off(&mut self) {
        self.live_pending = None;
        if self.live {
            if let Some(run) = self.run.as_mut() {
                let _ = run.client.send_live_stop();
            }
            self.live = false;
            if let Some(p) = &self.player {
                p.stop();
            }
            self.emit(SessionEvent::Live {
                on: false,
                provider: None,
                error: None,
            });
        }
    }

    fn stop_all(&mut self, by_user: bool) {
        self.runtime_stopped(None);
        self.live = false;
        self.active = false;
        self.ptt = false;
        if let Some(p) = &self.player {
            p.stop();
        }
        if let Some(run) = self.run.as_mut() {
            let _ = run.client.user_stop();
        }
        self.run = None;
        self.window_dirty = None;
        self.clear_confirms();
        self.emit(SessionEvent::Stopped { by_user });
        self.status("waiting", "Stopped");
    }

    fn tick(&mut self) {
        if self.live && self.live_pending.is_some_and(|t| t.elapsed() >= Duration::from_secs(5)) {
            self.live_off();
        }
        let external = self
            .external_task
            .clone()
            .filter(|_| self.active && self.voice_caps["write_hold_v1"] == true);
        if let Some(run) = self.run.as_mut() {
            run.client
                .watch_external_input(external.map(|(id, r)| (id, r, self.collab_epoch)));
        }
        let mut events: Vec<BrainEvent> = Vec::new();
        let mut drop_run = false;
        let structured = self.structured();
        let pointer = cursor_pos();
        let frontmost = self.frontmost_target();
        if let Some(run) = self.run.as_mut() {
            // The user's own input: Esc twice stops everything, other input
            // takes over while the agent acts (drive/dry-run).
            match run.client.poll_user() {
                Ok(Decision::KillAll) => {
                    let _ = run.client.release_input();
                    self.live = false;
                    self.active = false;
                    self.ptt = false;
                    if let Some(p) = &self.player {
                        p.stop();
                    }
                    drop_run = true;
                    (self.emit)(SessionEvent::Stopped { by_user: true });
                }
                Ok(Decision::Interrupt) => {
                    if run.client.input_taken_over() {
                        (self.emit)(SessionEvent::Voice(
                            self.collab_epoch,
                            serde_json::json!({"takeover":true}),
                        ));
                    }
                    (self.emit)(SessionEvent::Log("user input took over".into()));
                }
                Ok(Decision::Ignore) => {}
                Err(e) => {
                    (self.emit)(SessionEvent::Error {
                        code: "client".into(),
                        message: e,
                    });
                    drop_run = true;
                }
            }
            if !drop_run {
                if let Some((_, pending, pid)) = &self.window_dirty
                    && pending.take()
                {
                    let _ = run.client.send_window_dirty(*pid);
                }
                match run.client.pump(Duration::from_millis(3)) {
                    Ok(Some(ev)) => events.push(ev),
                    Ok(None) => {}
                    Err(e) => {
                        events.push(BrainEvent::Error(ErrorEvent {
                            code: "connection".into(),
                            message: e,
                            speech_fallback: None,
                        }));
                        drop_run = true;
                    }
                }
            }
            // A UIA event of the target arrived: re-read its tree and send the
            // table now, instead of waiting for the next 450 ms period. The
            // periodic capture below stays as the fallback; both go through
            // send_table's de-duplication, so one change is sent once.
            let mut refresh_failed = None;
            let refreshed = if (self.active || self.live) && !drop_run && !structured {
                match run.client.refresh_tick() {
                    Ok(sent) => sent,
                    Err(e) => {
                        refresh_failed = Some(e);
                        false
                    }
                }
            } else {
                false
            };
            if refreshed {
                self.last_capture_error = None;
                self.last_frame = Instant::now();
            }
            if let Some(e) = refresh_failed {
                let once = self
                    .last_capture_error
                    .is_none_or(|t| t.elapsed() >= Duration::from_secs(5));
                if once {
                    self.last_capture_error = Some(Instant::now());
                    (self.emit)(SessionEvent::Log(format!("refresh: {e}")));
                }
            }
            // Agent voice chunks from the brain are queued after the events
            // below: an interrupted reply stops the speaker first, so nothing
            // of it reaches the queue (the client already dropped its chunks).
            // Fresh frames while a task runs or Live is on. Structured tasks
            // never capture or send screen pixels.
            if (self.active || self.live) && !structured && self.last_frame.elapsed() >= FRAME_INTERVAL {
                match run.client.capture_once() {
                    Ok(_) => {
                        self.last_capture_error = None;
                    }
                    Err(e) => {
                        let once = self
                            .last_capture_error
                            .is_none_or(|t| t.elapsed() >= Duration::from_secs(5));
                        if once {
                            self.last_capture_error = Some(Instant::now());
                            (self.emit)(SessionEvent::Log(format!("capture: {e}")));
                        }
                    }
                }
                self.last_frame = Instant::now();
            }
            // client.state at about 1 Hz: pointer and held keys (the brain's
            // safety checks read it; frontmost is only the bound target).
            if self.last_state.elapsed() >= STATE_INTERVAL {
                if let Some((x, y)) = pointer {
                    let _ = run.client.send_state(Vec::new(), Point { x, y }, frontmost);
                }
                self.last_state = Instant::now();
            }
        }
        if drop_run {
            self.runtime_stopped(None);
            self.run = None;
            self.window_dirty = None;
            self.clear_confirms();
            self.active = false;
            self.status("waiting", "Session closed");
        }
        if self.run.as_mut().is_some_and(|r| r.client.take_recording_escape()) {
            self.voice_error("cancelled");
        }
        if self.run.as_ref().is_some_and(|r| r.client.input_taken_over()) {
            if !self.confirms.is_empty() {
                self.clear_confirms();
            }
            if self.voice_turn.is_some() {
                self.voice_error("user_takeover");
            }
        }
        for ev in events {
            self.on_brain_event(ev);
        }
        if (self.finish_pending || !self.pending_pcm.is_empty())
            && let Err(e) = self.flush_recording()
        {
            self.voice_error(e);
        }
        // Agent voice from the brain, after the events: an interrupted reply
        // above has already silenced the speaker, and the client dropped the
        // chunks that were still in flight for it.
        if let Some(run) = self.run.as_mut() {
            let chunks = run.client.take_voice_out();
            if !chunks.is_empty() && !self.player_failed && !self.muted_reply && !self.ptt {
                if self.player.is_none() {
                    match Player::new() {
                        Ok(p) => {
                            p.set_speech_listener(self.speech.listener());
                            self.player = Some(p);
                        }
                        Err(e) => {
                            self.player_failed = true;
                            (self.emit)(SessionEvent::Log(format!("speaker: {e}")));
                        }
                    }
                }
                if let Some(p) = self.player.as_mut() {
                    for c in &chunks {
                        p.push_pcm(c);
                    }
                }
            }
        }
        // Command results after the events: the Commands event above filled
        // `cmd_lines`, so a Result always finds its line and its step.
        let mut new_results: Vec<CommandResult> = Vec::new();
        if let Some(run) = self.run.as_ref()
            && self.seen_results < run.client.results.len()
        {
            new_results = run.client.results[self.seen_results..].to_vec();
        }
        if let Some(run) = self.run.as_ref() {
            self.seen_results = run.client.results.len();
        }
        for r in new_results {
            let line = self.cmd_lines.get(&r.cmd_id).cloned();
            self.emit(SessionEvent::Result {
                cmd_id: r.cmd_id,
                line,
                ok: r.ok,
                error: r.error,
            });
        }
        self.expire_confirms();
        // Speech transitions from the player listener (`push_pcm`/`stop`
        // above) and the real capture state, both at the end so the events
        // of this tick are already in front of them.
        if let Some((playing, interrupted)) = self.speech.take() {
            self.emit(SessionEvent::SpeechState { playing, interrupted });
        }
        self.sync_capture();
    }

    fn frontmost_target(&self) -> Option<TargetBinding> {
        let name = self.cfg.as_ref().filter(|c| !c.private_app.trim().is_empty())?;
        let target = win::find_target(name.private_app.trim()).ok()?;
        // SAFETY: read-only query of the foreground window.
        let fg = unsafe { windows::Win32::UI::WindowsAndMessaging::GetForegroundWindow() };
        let pid = win::probe::pid_of(fg);
        (win::probe::start_time(pid) == Some(target.start_time) && pid == target.pid).then_some(target)
    }

    fn on_brain_event(&mut self, ev: BrainEvent) {
        match ev {
            BrainEvent::Label(l) => {
                self.emit(SessionEvent::Label {
                    label: l.label,
                    detail: l.detail,
                });
            }
            BrainEvent::Say(s) => {
                self.emit(SessionEvent::Say(s.text));
            }
            BrainEvent::Error(e) => {
                if matches!(e.code.as_str(), "missing_key" | "dry_run_only") {
                    self.active = false;
                }
                self.emit(SessionEvent::Error {
                    code: e.code,
                    message: e.message,
                });
            }
            BrainEvent::Commands(c) => {
                let mut cmds = Vec::new();
                for cmd in &c.cmds {
                    self.cmd_lines.insert(
                        cmd.cmd_id.clone(),
                        freefall_client_core::typed::without_typed_text(&cmd.line),
                    );
                    cmds.push((
                        cmd.cmd_id.clone(),
                        freefall_client_core::typed::without_typed_text(&cmd.line),
                    ));
                    if let Some(mut d) = draw_from_line(&cmd.line) {
                        if let Some(m) = self.run.as_ref().and_then(|r| r.client.latest_mapping()) {
                            d["mapping"] = serde_json::json!({"region": m.0, "frame": m.1});
                        }
                        self.draw(d);
                    }
                }
                if !cmds.is_empty() {
                    self.emit(SessionEvent::Commands { cmds });
                }
            }
            BrainEvent::TaskUpdated(t) => {
                let id = match &t.task_id {
                    Value::String(s) => s.clone(),
                    other => other.to_string(),
                };
                let notes = notes_of(t.notes.as_ref());
                if matches!(t.state.as_str(), "done" | "stopped") {
                    self.active = false;
                    self.status("waiting", if t.state == "done" { "Done" } else { "Stopped" });
                }
                let phase = phase_of_freefall(&t.state).to_string();
                self.task_phase = phase.clone();
                // Freefall's own task, revision 0 (the protocol has none).
                self.emit(SessionEvent::TaskState {
                    id: id.clone(),
                    revision: 0,
                    phase,
                    title: t.title.clone(),
                    verified_count: None,
                    total: None,
                    source: "session".into(),
                });
                self.emit(SessionEvent::Task {
                    id,
                    state: t.state,
                    title: t.title,
                    notes,
                });
            }
            BrainEvent::ConfirmRequest(r) => {
                let wait = Duration::from_secs_f64(r.countdown_s.max(0.0)) + Duration::from_secs(1);
                self.confirms.push((r.confirm_id.clone(), Instant::now() + wait));
                self.emit(SessionEvent::Confirm {
                    confirm_id: r.confirm_id,
                    summary: r.summary,
                    countdown_s: r.countdown_s,
                });
            }
            BrainEvent::LiveState(s) => {
                if s.on && self.structured() {
                    if !self.live || self.live_pending.is_none() {
                        return;
                    }
                    if s.provider.as_deref() != Some("aivela-local") {
                        self.live_off();
                        return;
                    }
                }
                self.live_pending = None;
                if !s.on {
                    self.live = false;
                    if let Some(p) = &self.player {
                        p.stop();
                    }
                }
                self.emit(SessionEvent::Live {
                    on: s.on,
                    provider: s.provider,
                    error: s.error,
                });
            }
            BrainEvent::TurnHold(v) => {
                if let Some(t) = &self.voice_turn
                    && t["utterance_id"] == v["utterance_id"]
                    && !self.hold_ack
                {
                    if t["task_id"] != v["task_id"] || t["revision"] != v["revision"] || v["dispatch_blocked"] != true {
                        self.voice_error("hold_not_confirmed");
                        return;
                    }
                    self.hold_ack = true;
                    self.observed_hold = true;
                    self.emit(SessionEvent::Voice(self.collab_epoch, v));
                }
            }
            BrainEvent::TurnTranscript(v) => {
                if let Some(t) = &self.voice_turn
                    && t["utterance_id"] == v["utterance_id"]
                {
                    if matches!(v["kind"].as_str(), Some("final" | "error")) {
                        if self.ptt || self.finish_pending || !self.hold_ack {
                            self.voice_error(if v["kind"] == "error" {
                                "turn_rejected"
                            } else {
                                "early_final"
                            });
                            return;
                        }
                        if let Some(run) = self.run.as_mut() {
                            run.client
                                .complete_bound_audio(crate::collaboration::field(t, "utterance_id"));
                        }
                        self.voice_turn = None;
                    }
                    self.emit(SessionEvent::Voice(self.collab_epoch, v));
                }
            }
            BrainEvent::LiveTranscript(t) => {
                let role = match t.role {
                    freefall_protocol::brain::Speaker::User => "user",
                    freefall_protocol::brain::Speaker::Agent => "agent",
                };
                self.emit(SessionEvent::Transcript {
                    role: role.into(),
                    text: t.text,
                    is_final: t.is_final.unwrap_or(true),
                });
            }
            BrainEvent::LiveActivity(a) => {
                // The user talked over the agent: drop what the speaker has
                // not played yet. The microphone and the session stay on.
                if a.interrupted == Some(true) {
                    if let Some(p) = &self.player {
                        p.stop();
                    }
                    // The player listener also reports this; state it here so
                    // the interruption is visible even without a player.
                    self.speech.dirty.store(false, Ordering::Relaxed);
                    self.emit(SessionEvent::SpeechState {
                        playing: false,
                        interrupted: true,
                    });
                }
            }
            BrainEvent::InkDraw(d) => {
                let mut value = serde_json::to_value(&d).unwrap_or(Value::Null);
                if let Some(m) = self.run.as_ref().and_then(|r| r.client.latest_mapping()) {
                    value["mapping"] = serde_json::json!({"region": m.0, "frame": m.1});
                }
                self.draw(value);
            }
            BrainEvent::RuntimeReady(r) => {
                // The endpoint is only accepted on an owner-verified brain
                // connection, for this exact session, over loopback, with a
                // fresh generation and a well-formed per-run token. The token
                // goes to the bridge only, never to the UI/logs.
                let owner = self.cfg.as_ref().is_some_and(|c| c.owner_token.is_some());
                let session_ok = self.session_id.as_deref() == Some(r.control.origin.as_str());
                let host_ok = matches!(r.control.host.as_str(), "127.0.0.1" | "localhost");
                let token_ok = r.control.token.len() >= 32 && r.control.token.chars().all(|c| c.is_ascii_graphic());
                let generation_ok = r.generation > self.runtime_generation;
                if owner
                    && session_ok
                    && host_ok
                    && token_ok
                    && generation_ok
                    && r.control.port != 0
                    && let Some(tx) = self.runtime.clone()
                {
                    // The first ready message can arrive while the first text
                    // is awaiting hosted-service consent. It is still this session.
                    if self.runtime_origin.is_some() {
                        self.invalidate_bound();
                        self.external_task = None;
                        self.publish_capabilities(Capabilities::NONE);
                        self.emit(SessionEvent::TaskRun(None));
                    } else {
                        self.collab_epoch += 1;
                        self.emit(SessionEvent::CollabReset(self.collab_epoch));
                    }
                    self.runtime_origin = Some(r.control.origin.clone());
                    self.runtime_generation = r.generation;
                    let _ = tx.send(BridgeUpdate::Ready(Endpoint {
                        host: r.control.host,
                        port: r.control.port,
                        token: r.control.token,
                        origin: r.control.origin,
                        generation: r.generation,
                    }));
                } else {
                    let why = if !owner {
                        "brain connection is not owner-verified"
                    } else if !session_ok {
                        "origin is not this session"
                    } else if !host_ok {
                        "control host is not loopback"
                    } else if !token_ok || r.control.port == 0 {
                        "control endpoint is malformed"
                    } else if !generation_ok {
                        "generation is stale"
                    } else {
                        "bridge is not connected"
                    };
                    self.emit(SessionEvent::Log(format!("runtime.ready refused: {why}")));
                }
            }
            BrainEvent::RuntimeStopped(s) => {
                if s.generation >= self.runtime_generation && self.cfg.as_ref().is_some_and(|c| c.owner_token.is_some())
                {
                    // A late ready from this generation must not resurrect
                    // an already revoked endpoint. Do not relay arbitrary
                    // server error strings (they can contain sensitive data).
                    self.runtime_generation = s.generation;
                    self.runtime_stopped(Some(s.generation));
                    if s.reason.starts_with("MissingKey:") {
                        self.status("error", "Missing API key. Save the provider key in Models and retry.");
                    } else if s.reason.contains("did not become healthy") {
                        self.status(
                            "error",
                            "OpenCode did not respond. Check local loopback access for opencode.exe.",
                        );
                    } else if s.reason.contains("no verified OpenCode configuration") {
                        self.status(
                            "error",
                            "OpenCode requires DeepSeek. Select the native engine for this provider.",
                        );
                    }
                }
            }
            BrainEvent::SessionCreated(_) | BrainEvent::AxQuery(_) | BrainEvent::Other(_) => {}
        }
    }

    /// A runtime stopped, failed or its connection went away: withdraw the
    /// bridge endpoint, disable the capabilities and make a live external
    /// task visibly unknown instead of leaving the last view in place.
    fn runtime_stopped(&mut self, generation: Option<u64>) {
        self.invalidate_bound();
        self.emit(SessionEvent::TaskRun(None));
        if let Some(tx) = &self.runtime {
            let _ = tx.send(BridgeUpdate::Stopped { generation });
        }
        if !self.capabilities.all_false() {
            self.publish_capabilities(Capabilities::NONE);
        }
        let was_live = !matches!(
            self.task_phase.as_str(),
            "done" | "completed" | "failed" | "cancelled" | "canceled" | "stopped" | "aborted" | "unknown"
        );
        if let Some((id, revision)) = self.external_task.take()
            && was_live
        {
            self.emit(SessionEvent::TaskState {
                id,
                revision,
                phase: "unknown".into(),
                title: String::new(),
                verified_count: None,
                total: None,
                source: "aivela".into(),
            });
        }
        self.task_phase = "unknown".into();
    }

    /// Map a bridge follow target from table/frame pixels to global physical
    /// pixels with the real newest capture mapping, then emit the overlay
    /// command. No mapping, no target app, an invalid rect or an expired
    /// target removes the annotation instead of guessing a position.
    fn publish_annotation(&mut self, annotation_id: String, update: Option<Value>) {
        let mut upsert = None;
        if let Some(update) = update
            && self.cfg.as_ref().is_some_and(|c| !c.private_app.trim().is_empty())
            && let Some(run) = self.run.as_ref()
            && let Some((region, frame)) = run.client.latest_mapping()
        {
            let rect = annotation_rect(&update);
            let fw = frame[0] as f64;
            let fh = frame[1] as f64;
            let valid =
                region.iter().all(|v| v.is_finite()) && region[2] > 0.0 && region[3] > 0.0 && fw > 0.0 && fh > 0.0;
            if valid
                && let Some([rx, ry, rw, rh]) = rect
                && rw > 0.0
                && rh > 0.0
            {
                let sx = region[2] / fw;
                let sy = region[3] / fh;
                let gx = region[0] + rx * sx;
                let gy = region[1] + ry * sy;
                let gw = rw * sx;
                let gh = rh * sy;
                if [gx, gy, gw, gh].iter().all(|v| v.is_finite() && v.abs() < 1.0e7) {
                    self.overlay_seq += 1;
                    let seq = self.overlay_seq;
                    let label = update.get("label").and_then(Value::as_str).unwrap_or("");
                    upsert = Some(OverlayCommand::Upsert(serde_json::json!({
                        "op": "upsert",
                        "annotation_id": annotation_id,
                        "rect": {
                            "x": gx.round() as i32,
                            "y": gy.round() as i32,
                            "w": gw.round().max(1.0) as i32,
                            "h": gh.round().max(1.0) as i32,
                        },
                        "label": label,
                        "style": "outline",
                        "ttl_ms": 1200,
                        "generation": 0,
                        "seq": seq,
                    })));
                }
            }
        }
        let cmd = upsert.unwrap_or(OverlayCommand::Remove(annotation_id));
        self.emit(SessionEvent::Overlay(cmd));
    }

    /// One drawing from the brain: emit the Manager's `Draw` (unchanged) and
    /// the overlay command UI-E consumes, from the same point (contract 9).
    /// V2 trusted presentation overlay command: global physical pixels,
    /// bounded id/label/ttl/kind/style; never HTML and never a confirmation.
    fn publish_presentation(&mut self, value: Value) {
        let op = value.get("op").and_then(Value::as_str).unwrap_or("upsert");
        // A watch response can arrive after physical input has already
        // revoked the local fence. Always allow removal, never repaint.
        if !matches!(op, "clear" | "remove")
            && self.run.as_ref().is_some_and(|r| r.client.input_taken_over())
        {
            return;
        }
        match op {
            "clear" => {
                let generation = value.get("generation").and_then(Value::as_u64).unwrap_or(0);
                let seq = value.get("seq").and_then(Value::as_u64).unwrap_or(0);
                self.emit(SessionEvent::Overlay(OverlayCommand::Clear { generation, seq }));
            }
            "remove" => {
                if let Some(id) = value
                    .get("annotation_id")
                    .or_else(|| value.get("id"))
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty() && s.len() <= 128)
                {
                    self.emit(SessionEvent::Overlay(OverlayCommand::Remove(id.to_string())));
                }
            }
            _ => {
                let Some(id) = value
                    .get("annotation_id")
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty() && s.len() <= 128)
                else {
                    return;
                };
                let Some(rect) = value.get("rect").and_then(Value::as_object) else {
                    return;
                };
                let num = |k: &str| rect.get(k).and_then(Value::as_i64);
                let (Some(x), Some(y), Some(w), Some(h)) = (num("x"), num("y"), num("w"), num("h")) else {
                    return;
                };
                if w <= 0
                    || h <= 0
                    || w > 1_000_000
                    || h > 1_000_000
                    || x.abs() > 1_000_000_000
                    || y.abs() > 1_000_000_000
                {
                    return;
                }
                let label: String = value
                    .get("label")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .chars()
                    .filter(|c| !c.is_control())
                    .take(240)
                    .collect();
                let kind = value
                    .get("kind")
                    .and_then(Value::as_str)
                    .filter(|k| matches!(*k, "outline" | "highlight" | "pointer" | "arrow" | "text" | "region"))
                    .unwrap_or("outline");
                let style = value
                    .get("style")
                    .and_then(Value::as_str)
                    .filter(|s| matches!(*s, "accent" | "info" | "success" | "warning" | "danger"))
                    .unwrap_or("accent");
                let ttl_ms = value
                    .get("ttl_ms")
                    .and_then(Value::as_u64)
                    .unwrap_or(1200)
                    .clamp(100, 8000);
                let generation = value.get("generation").and_then(Value::as_u64).unwrap_or(0);
                let seq = value.get("seq").and_then(Value::as_u64).unwrap_or(0);
                let category = value.get("category").cloned().unwrap_or(Value::Null);
                let command = serde_json::json!({
                    "op": "upsert",
                    "annotation_id": id,
                    "rect": {"x": x, "y": y, "w": w, "h": h},
                    "label": label,
                    "style": style,
                    "kind": kind,
                    "ttl_ms": ttl_ms,
                    "generation": generation,
                    "seq": seq,
                    "category": category,
                });
                self.emit(SessionEvent::Overlay(OverlayCommand::Upsert(command)));
            }
        }
    }

    /// The v1 shapes carry no annotation id, so `Upsert` carries the shape
    /// itself; a `clear` line becomes `Clear` at the worker's own sequence.
    fn draw(&mut self, value: Value) {
        let clear = value.get("shape").and_then(Value::as_str) == Some("clear");
        self.overlay_seq += 1;
        let cmd = if clear {
            OverlayCommand::Clear {
                generation: 0,
                seq: self.overlay_seq,
            }
        } else {
            OverlayCommand::Upsert(value.clone())
        };
        self.emit(SessionEvent::Draw(value));
        self.emit(SessionEvent::Overlay(cmd));
    }

    /// Close every confirmation card still on screen (a stop, a reconnect):
    /// nothing is left waiting for an answer that can no longer be used.
    fn clear_confirms(&mut self) {
        let pending: Vec<String> = self.confirms.drain(..).map(|(id, _)| id).collect();
        for id in pending {
            self.emit(SessionEvent::ConfirmDone {
                confirm_id: id,
                approved: false,
                timed_out: false,
            });
        }
    }

    /// A confirmation the user never answered is a denial (the brain also
    /// times out on its own; this answers it from the client side and
    /// closes the card).
    fn expire_confirms(&mut self) {
        let now = Instant::now();
        let mut expired = Vec::new();
        self.confirms.retain(|(id, at)| {
            if *at <= now {
                expired.push(id.clone());
                false
            } else {
                true
            }
        });
        for id in expired {
            if let Some(run) = self.run.as_mut() {
                let _ = run.client.answer_confirm(&id, false);
            }
            self.emit(SessionEvent::ConfirmDone {
                confirm_id: id,
                approved: false,
                timed_out: true,
            });
        }
    }

    fn shutdown(&mut self) {
        self.cancel_recording();
        self.live = false;
        self.ptt = false;
        if let Some(p) = &self.player {
            p.stop();
        }
        if let Some(run) = self.run.as_mut() {
            let _ = run.client.release_input();
        }
        self.run = None;
        self.window_dirty = None;
    }
}

/// Split a command line into words, keeping quoted strings together.
fn tokens(line: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    let mut quote: Option<char> = None;
    let mut had = false;
    for ch in line.chars() {
        match quote {
            Some(q) => {
                if ch == q {
                    quote = None;
                } else {
                    cur.push(ch);
                }
            }
            None => {
                if ch == '"' || ch == '\'' {
                    quote = Some(ch);
                    had = true;
                } else if ch.is_whitespace() || ch == ',' {
                    if !cur.is_empty() || had {
                        out.push(std::mem::take(&mut cur));
                        had = false;
                    }
                } else {
                    cur.push(ch);
                }
            }
        }
    }
    if !cur.is_empty() || had {
        out.push(cur);
    }
    out
}

/// The v1 overlay lines the brain sends to clients without the `draw`
/// capability: `point`, `circle`, `arrow`, `highlight`, `clear`. Frame
/// pixels; the overlay applies the capture mapping.
fn draw_from_line(line: &str) -> Option<Value> {
    let toks = tokens(line.trim());
    let verb = toks.first()?.to_ascii_lowercase();
    let num = |i: usize| -> Option<f64> { toks.get(i)?.parse::<f64>().ok() };
    let label = |from: usize| -> Option<String> {
        let rest: Vec<&str> = toks.iter().skip(from).map(|s| s.as_str()).collect();
        let joined = rest.join(" ").trim().to_string();
        (!joined.is_empty()).then_some(joined)
    };
    match verb.as_str() {
        "clear" => Some(serde_json::json!({"shape": "clear", "params": {}, "ttl_ms": 0})),
        "point" => {
            let (x, y) = (num(1)?, num(2)?);
            let mut params = serde_json::json!({ "x": x, "y": y });
            if let Some(l) = label(3) {
                params["label"] = serde_json::json!(l);
            }
            Some(serde_json::json!({"shape": "point", "params": params, "ttl_ms": 4500, "color": "#14b8a6"}))
        }
        "circle" => {
            let (x, y, r) = (num(1)?, num(2)?, num(3)?);
            Some(
                serde_json::json!({"shape": "circle", "params": {"x": x, "y": y, "r": r}, "ttl_ms": 6000, "color": "#3b82f6"}),
            )
        }
        "arrow" => {
            let (x1, y1, x2, y2) = (num(1)?, num(2)?, num(3)?, num(4)?);
            let mut params = serde_json::json!({"x1": x1, "y1": y1, "x2": x2, "y2": y2});
            if let Some(l) = label(5) {
                params["label"] = serde_json::json!(l);
            }
            Some(serde_json::json!({"shape": "arrow", "params": params, "ttl_ms": 6000, "color": "#3b82f6"}))
        }
        "highlight" => {
            let (x, y, w, h) = (num(1)?, num(2)?, num(3)?, num(4)?);
            Some(
                serde_json::json!({"shape": "highlight", "params": {"x": x, "y": y, "w": w, "h": h}, "ttl_ms": 6000, "color": "#3b82f6"}),
            )
        }
        _ => None,
    }
}

/// A table/frame-space rectangle from a follow update: either `[x,y,w,h]`
/// or `{x,y,w,h}`; finite numbers only.
fn annotation_rect(update: &Value) -> Option<[f64; 4]> {
    let rect = update.get("rect")?;
    let nums: Vec<f64> = if let Some(arr) = rect.as_array() {
        arr.iter().map(Value::as_f64).collect::<Option<Vec<_>>>()?
    } else if rect.is_object() {
        ["x", "y", "w", "h"]
            .iter()
            .map(|k| rect.get(*k).and_then(Value::as_f64))
            .collect::<Option<Vec<_>>>()?
    } else {
        return None;
    };
    if nums.len() != 4 || nums.iter().any(|v| !v.is_finite()) {
        return None;
    }
    Some([nums[0], nums[1], nums[2], nums[3]])
}

/// Map a Freefall `TaskUpdated.state` onto the contract phase vocabulary
/// (contract section 5). `active` is the running task; `queued`, `done` and
/// `stopped` pass through; anything else is `unknown`.
pub fn phase_of_freefall(state: &str) -> &'static str {
    match state {
        "queued" => "queued",
        "active" => "running",
        "done" => "done",
        "stopped" => "stopped",
        _ => "unknown",
    }
}

fn notes_of(notes: Option<&Value>) -> Vec<String> {
    match notes {
        Some(Value::Array(items)) => items.iter().filter_map(|v| v.as_str().map(str::to_string)).collect(),
        Some(Value::String(s)) => vec![s.clone()],
        _ => Vec::new(),
    }
}

/// Launch an app, folder or URL for the brain's `open "Name"` line. Drive
/// mode and a matching Background target reach here only after the session's
/// own mode/scope gate. ShellExecuteW returns a value above 32 on success.
fn open_with_shell(target: &str) -> Result<(), String> {
    use windows::Win32::UI::Shell::ShellExecuteW;
    use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;
    use windows::core::PCWSTR;
    fn wide(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }
    let name = target.trim();
    if name.is_empty() || name.chars().any(char::is_control) {
        return Err("bad_command: open needs an app or folder name".into());
    }
    let verb = wide("open");
    let try_file = |file_name: &str| -> isize {
        let file = wide(file_name);
        // SAFETY: NUL-terminated wide strings and a valid show command.
        let result = unsafe {
            ShellExecuteW(
                None,
                PCWSTR(verb.as_ptr()),
                PCWSTR(file.as_ptr()),
                PCWSTR::null(),
                PCWSTR::null(),
                SW_SHOWNORMAL,
            )
        };
        result.0 as isize
    };
    let mut rc = try_file(name);
    // ShellExecute resolves URLs, folders and existing paths; a bare app name
    // such as "Notepad" is retried with ".exe" when it has no extension.
    if rc <= 32 && !name.contains('.') && !name.contains('\\') && !name.contains('/') && !name.contains(':') {
        rc = try_file(&format!("{name}.exe"));
    }
    if rc > 32 {
        Ok(())
    } else {
        Err(format!("bad_command: cannot open {name:?} (ShellExecute {rc})"))
    }
}

pub(crate) fn cursor_pos() -> Option<(f64, f64)> {
    let mut p = windows::Win32::Foundation::POINT::default();
    // SAFETY: valid out pointer; read-only query of the pointer position.
    unsafe { windows::Win32::UI::WindowsAndMessaging::GetCursorPos(&mut p).ok()? };
    Some((p.x as f64, p.y as f64))
}

/// Visible top-level apps for the Private-mode picker: executable stem and
/// window title, topmost first, one entry per executable.
pub fn list_apps() -> Vec<AppInfo> {
    let own_pid = std::process::id();
    let mut seen: Vec<AppInfo> = Vec::new();
    let mut known: HashMap<String, usize> = HashMap::new();
    for w in win::probe::raw_windows() {
        if !w.visible || w.cloaked {
            continue;
        }
        if fw::winlist::is_shell_window(&w.class) {
            continue;
        }
        let (pid, hwnd) = fw::winlist::owner(&w);
        if pid == 0 || pid == own_pid {
            continue;
        }
        let Some(path) = win::probe::image_path(pid) else {
            continue;
        };
        let Some(stem) = Path::new(&path).file_stem().and_then(|s| s.to_str()) else {
            continue;
        };
        if stem.eq_ignore_ascii_case("applicationframehost") || stem.eq_ignore_ascii_case("searchhost") {
            continue;
        }
        let key = stem.to_lowercase();
        let title = win::probe::title(hwnd);
        if let Some(&idx) = known.get(&key) {
            if seen[idx].title.is_empty() && !title.is_empty() {
                seen[idx].title = title;
            }
            continue;
        }
        let title = if title.trim().is_empty() {
            stem.to_string()
        } else {
            title
        };
        known.insert(key, seen.len());
        seen.push(AppInfo {
            exe: stem.to_string(),
            title,
        });
    }
    seen
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc::channel;

    fn emit_into() -> (Emit, std::sync::mpsc::Receiver<SessionEvent>) {
        let (tx, rx) = channel();
        let emit: Emit = Box::new(move |ev| {
            let _ = tx.send(ev);
        });
        (emit, rx)
    }

    #[test]
    fn level_throttle_is_about_fifteen_hz_and_drops_repeats() {
        let mut t = LevelThrottle::new();
        let t0 = Instant::now();
        assert_eq!(t.accept(0.30, t0), Some(0.30));
        // Inside the interval: nothing.
        assert_eq!(t.accept(0.90, t0 + Duration::from_millis(10)), None);
        // After it, a real change passes; a repeated value does not.
        assert_eq!(t.accept(0.60, t0 + Duration::from_millis(80)), Some(0.60));
        assert_eq!(t.accept(0.600, t0 + Duration::from_millis(160)), None);
        // Out of range is clamped, nonsense is dropped.
        assert_eq!(t.accept(3.0, t0 + Duration::from_millis(240)), Some(1.0));
        assert_eq!(t.accept(f32::NAN, t0 + Duration::from_millis(400)), None);
    }

    #[test]
    fn control_is_refused_until_a_capability_is_published() {
        let (emit, rx) = emit_into();
        let mut w = Worker::new(emit, SpawnHooks::default(), None);
        w.on_task_control("t1".into(), 0, TaskOp::Pause);
        match rx.recv().unwrap() {
            SessionEvent::TaskControl {
                accepted, error, kind, ..
            } => {
                assert!(!accepted);
                assert_eq!(error.as_deref(), Some("not supported"));
                assert_eq!(kind, "pause");
            }
            other => panic!("unexpected {other:?}"),
        }
    }

    #[test]
    fn control_needs_the_current_task_and_revision() {
        let (emit, rx) = emit_into();
        let (ctl_tx, ctl_rx) = channel();
        let mut w = Worker::new(
            emit,
            SpawnHooks {
                control: Some(ctl_tx),
                runtime: None,
                stop_voice: None,
            },
            None,
        );
        w.publish_capabilities(Capabilities {
            pause: true,
            resume: true,
            revise: true,
            cancel: true,
            target_tracking: false,
        });
        w.external_task = Some(("t1".into(), 2));
        // Another task id: refused without reaching the bridge.
        w.on_task_control("t9".into(), 2, TaskOp::Pause);
        // A stale revision: refused too.
        w.on_task_control("t1".into(), 1, TaskOp::Pause);
        assert!(ctl_rx.try_recv().is_err());
        // The current pair goes through to the bridge, which answers.
        w.on_task_control(
            "t1".into(),
            2,
            TaskOp::Revise {
                instruction: "sort by date".into(),
            },
        );
        let req = ctl_rx.recv().unwrap();
        assert_eq!(req.task_id, "t1");
        assert_eq!(req.revision, 2);
        assert_eq!(req.op.kind(), "revise");
    }

    #[test]
    fn old_hold_or_wrong_revision_never_releases_buffered_audio() {
        let (mut w, _, _) = owner_worker();
        w.voice_turn = Some(serde_json::json!({"utterance_id":"u.1","task_id":"A","revision":2}));
        w.ptt = true;
        w.recording_epoch = 7;
        w.on_command(UiCommand::AudioChunk(6, vec![3, 4]));
        w.on_command(UiCommand::AudioChunk(7, vec![1, 2]));
        assert_eq!(w.pending_pcm.len(), 1);
        assert!(w.flush_recording().is_ok()); // no client, no send before the ACK
        w.on_brain_event(BrainEvent::TurnHold(
            serde_json::json!({"utterance_id":"old","task_id":"A","revision":2,"dispatch_blocked":true}),
        ));
        assert!(!w.hold_ack);
        w.on_brain_event(BrainEvent::TurnHold(
            serde_json::json!({"utterance_id":"u.1","task_id":"A","revision":3,"dispatch_blocked":true}),
        ));
        assert!(w.pending_pcm.is_empty() && !w.hold_ack && w.voice_turn.is_none());
    }
    #[test]
    fn a_bound_cancel_after_release_discards_audio_before_the_hold() {
        let (mut w, _, _) = owner_worker();
        w.voice_turn = Some(serde_json::json!({"utterance_id":"u.2","task_id":"A","revision":3}));
        w.ptt = true;
        w.recording_epoch = 7;
        w.on_command(UiCommand::AudioChunk(7, vec![1, 2]));
        w.on_command(UiCommand::AudioEnd(7));
        assert!(w.finish_pending);
        w.on_command(UiCommand::CancelRecording);
        w.on_brain_event(BrainEvent::TurnHold(
            serde_json::json!({"utterance_id":"u.2","task_id":"A","revision":3,"dispatch_blocked":true}),
        ));
        assert!(w.pending_pcm.is_empty() && !w.finish_pending && !w.hold_ack);
    }

    #[test]
    fn stop_speaking_silences_voice_without_stopping_the_task() {
        let (emit, rx) = emit_into();
        let (voice_tx, voice_rx) = channel();
        let mut w = Worker::new(
            emit,
            SpawnHooks {
                control: None,
                runtime: None,
                stop_voice: Some(Box::new(move || {
                    let _ = voice_tx.send(());
                })),
            },
            None,
        );
        w.active = true;
        w.stop_speaking();
        assert!(voice_rx.try_recv().is_ok(), "the voice stop hook ran");
        match rx.recv().unwrap() {
            SessionEvent::SpeechState { playing, .. } => assert!(!playing),
            other => panic!("unexpected {other:?}"),
        }
        // The task is untouched: the worker still holds its run state.
        assert!(w.active);
        // No Stopped event followed.
        assert!(rx.try_recv().is_err());
    }

    #[test]
    fn freefall_phases_map_to_the_contract_vocabulary() {
        assert_eq!(phase_of_freefall("queued"), "queued");
        assert_eq!(phase_of_freefall("active"), "running");
        assert_eq!(phase_of_freefall("done"), "done");
        assert_eq!(phase_of_freefall("stopped"), "stopped");
        assert_eq!(phase_of_freefall("something new"), "unknown");
    }

    #[test]
    fn capture_state_is_published_only_on_change() {
        let (emit, rx) = emit_into();
        let mut w = Worker::new(emit, SpawnHooks::default(), None);
        w.sync_capture();
        assert!(matches!(
            rx.recv().unwrap(),
            SessionEvent::CaptureState { streaming: false, .. }
        ));
        w.active = true;
        w.sync_capture();
        assert!(matches!(
            rx.recv().unwrap(),
            SessionEvent::CaptureState { streaming: true, .. }
        ));
        w.sync_capture();
        assert!(rx.try_recv().is_err(), "unchanged capture emits nothing");
    }

    fn owner_worker() -> (
        Worker,
        std::sync::mpsc::Receiver<BridgeUpdate>,
        std::sync::mpsc::Receiver<SessionEvent>,
    ) {
        let (emit, rx) = emit_into();
        let (rt_tx, rt_rx) = channel();
        let mut w = Worker::new(
            emit,
            SpawnHooks {
                runtime: Some(rt_tx),
                ..SpawnHooks::default()
            },
            None,
        );
        w.cfg = Some(Configure {
            brain_url: "ws://127.0.0.1:8765/v1/session".into(),
            owner_token: Some("owner-token-for-test".into()),
            mode: Mode::DryRun,
            private_app: String::new(),
            drive_consent: false,
            structured: false,
        });
        w.session_id = Some("s_1".into());
        (w, rt_rx, rx)
    }

    fn ready(generation: u64, host: &str, token_len: usize, origin: &str) -> BrainEvent {
        BrainEvent::RuntimeReady(freefall_client_core::protocol::RuntimeReady {
            generation,
            backend: Some("opencode".into()),
            control: freefall_client_core::protocol::RuntimeControl {
                host: host.into(),
                port: 5000,
                token: "a".repeat(token_len),
                origin: origin.into(),
            },
            capabilities: None,
        })
    }

    #[test]
    fn configure_is_not_proof_and_stopped_generations_stay_revoked() {
        let (mut w, bridge, ui) = owner_worker();
        w.status("waiting", "Ready");
        assert!(matches!(
            ui.recv().unwrap(),
            SessionEvent::Status { verified: false, .. }
        ));
        w.on_brain_event(BrainEvent::RuntimeStopped(
            freefall_client_core::protocol::RuntimeStopped {
                generation: 2,
                reason: "MissingKey: private details".into(),
            },
        ));
        assert!(
            ui.try_iter()
                .any(|e| matches!(e, SessionEvent::Status { phase, detail, .. }
            if phase == "error" && detail.contains("Missing API key") && !detail.contains("private")))
        );
        w.on_brain_event(ready(2, "127.0.0.1", 32, "s_1"));
        assert!(!bridge.try_iter().any(|e| matches!(e, BridgeUpdate::Ready(_))));
        w.on_brain_event(ready(3, "127.0.0.1", 32, "s_1"));
        assert!(bridge.try_iter().any(|e| matches!(e, BridgeUpdate::Ready(_))));
    }

    #[test]
    fn runtime_ready_needs_owner_session_loopback_token_and_generation() {
        let (mut w, rt_rx, _rx) = owner_worker();
        // Wrong origin, non-loopback host, short token: all ignored.
        w.on_brain_event(ready(1, "127.0.0.1", 32, "s_other"));
        w.on_brain_event(ready(1, "10.0.0.5", 32, "s_1"));
        w.on_brain_event(ready(1, "127.0.0.1", 12, "s_1"));
        assert!(rt_rx.try_recv().is_err(), "no invalid endpoint reaches the bridge");
        // The valid one reaches the bridge with its generation.
        w.on_brain_event(ready(1, "127.0.0.1", 32, "s_1"));
        match rt_rx.try_recv().unwrap() {
            BridgeUpdate::Ready(ep) => {
                assert_eq!(
                    (ep.host.as_str(), ep.port, ep.origin.as_str(), ep.generation),
                    ("127.0.0.1", 5000, "s_1", 1)
                );
                assert_eq!(ep.token.len(), 32);
                assert!(!format!("{ep:?}").contains("aaaaaaaa"));
            }
            other => panic!("unexpected {other:?}"),
        }
        // Replaying an old generation is refused; a newer one is accepted.
        w.on_brain_event(ready(1, "127.0.0.1", 32, "s_1"));
        assert!(rt_rx.try_recv().is_err());
        w.on_brain_event(ready(2, "localhost", 32, "s_1"));
        assert!(matches!(rt_rx.try_recv().unwrap(), BridgeUpdate::Ready(ep) if ep.generation == 2));

        // A non-owner connection never starts a runtime.
        let (mut w2, rt_rx2, _rx2) = owner_worker();
        w2.cfg.as_mut().unwrap().owner_token = None;
        w2.on_brain_event(ready(1, "127.0.0.1", 32, "s_1"));
        assert!(rt_rx2.try_recv().is_err());
    }

    #[test]
    fn runtime_stopped_clears_capabilities_and_marks_a_live_task_unknown() {
        let (mut w, rt_rx, rx) = owner_worker();
        w.publish_capabilities(Capabilities {
            pause: true,
            resume: true,
            revise: true,
            cancel: true,
            target_tracking: true,
        });
        w.external_task = Some(("t1".into(), 3));
        w.task_phase = "running".into();
        w.on_brain_event(BrainEvent::RuntimeStopped(
            freefall_client_core::protocol::RuntimeStopped {
                generation: 1,
                reason: "session closed".into(),
            },
        ));
        assert!(matches!(
            rt_rx.try_recv().unwrap(),
            BridgeUpdate::Stopped { generation: Some(1) }
        ));
        let mut state = None;
        let mut cleared_caps = false;
        while let Ok(ev) = rx.try_recv() {
            match ev {
                SessionEvent::Capabilities {
                    pause,
                    resume,
                    revise,
                    cancel,
                    target_tracking,
                } => {
                    cleared_caps = !(pause || resume || revise || cancel || target_tracking);
                }
                SessionEvent::TaskState {
                    id,
                    revision,
                    phase,
                    source,
                    ..
                } => {
                    state = Some((id, revision, phase, source));
                }
                _ => {}
            }
        }
        assert!(cleared_caps, "capabilities are withdrawn");
        assert_eq!(state, Some(("t1".into(), 3, "unknown".into(), "aivela".into())));
    }

    #[test]
    fn pending_consent_cannot_be_overwritten_or_applied_to_a_different_scope() {
        let (mut w, _rt_rx, rx) = owner_worker();
        w.runtime_origin = Some("s_1".into());
        w.collab_epoch = 5;
        let consent = std::env::temp_dir().join(format!(
            "aivela-consent-{}-{:?}.json",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        w.gate = consent::Gate::new(Some(consent.clone()), false, Box::new(|_| None));
        w.recipients = vec!["example.org".into()];
        let mut action = serde_json::json!({"cmd":"enqueue","command_id":"first","text":"example","scope":"",
            "session_generation":5,"mode":w.cfg.as_ref().unwrap().mode.as_str()});
        w.bound_action(action.clone());
        action["command_id"] = serde_json::json!("second");
        w.bound_action(action);
        assert_eq!(w.pending_action.as_ref().unwrap()["command_id"], "first");
        w.cfg.as_mut().unwrap().private_app = "other".into();
        w.on_command(UiCommand::ConsentAccept {
            recipients: w.recipients.clone(),
        });
        let _ = std::fs::remove_file(consent);
        assert!(w.pending_action.is_none());
        let results: Vec<_> = rx
            .try_iter()
            .filter_map(|event| match event {
                SessionEvent::CollabResult(5, row) => Some(row),
                _ => None,
            })
            .collect();
        assert_eq!(results.len(), 2);
        assert_eq!(results[0]["command_id"], "second");
        assert_eq!(results[1]["error"], "Scope changed");
    }

    #[test]
    fn published_external_task_is_marked_with_its_source() {
        let (mut w, _rt_rx, rx) = owner_worker();
        w.runtime_origin = Some("local".into());
        w.runtime_generation = 2;
        w.on_command(UiCommand::PublishCapabilities(
            "local".into(),
            1,
            Capabilities {
                pause: true,
                ..Capabilities::NONE
            },
        ));
        assert!(w.capabilities.all_false());
        w.on_command(UiCommand::PublishTask(
            "local".into(),
            2,
            Some(ExternalTask {
                id: "t1".into(),
                revision: 4,
                phase: "running".into(),
                title: "Fill the form".into(),
                verified_count: Some(1),
                total: Some(3),
                app: Some("Notepad".into()),
                mode: Some("background".into()),
                started_at: Some(1.0),
                updated_at: Some(2.0),
                finished_at: None,
                last_error: String::new(),
                result_summary: String::new(),
                steps: Vec::new(),
            }),
        ));
        w.on_command(UiCommand::PublishTask("local".into(), 1, None));
        assert_eq!(w.external_task, Some(("t1".into(), 4)));
        let mut saw_busy = false;
        let mut state = None;
        while let Ok(ev) = rx.try_recv() {
            match ev {
                SessionEvent::Status { phase, detail, .. } => {
                    saw_busy = phase == "busy" && detail == "Working…";
                }
                SessionEvent::TaskState {
                    id,
                    revision,
                    phase,
                    source,
                    verified_count,
                    total,
                    ..
                } => {
                    state = Some((id, revision, phase, source, verified_count, total));
                }
                _ => {}
            }
        }
        assert!(saw_busy, "a running external task marks capture/status busy");
        let (id, revision, phase, source, verified_count, total) = state.expect("TaskState published");
        assert_eq!(
            (id.as_str(), revision, phase.as_str(), source.as_str()),
            ("t1", 4, "running", "aivela")
        );
        assert_eq!((verified_count, total), (Some(1), Some(3)));
    }

    #[test]
    fn annotation_rect_accepts_arrays_and_objects_only() {
        assert_eq!(
            annotation_rect(&serde_json::json!({"rect": [1, 2, 30, 40]})),
            Some([1.0, 2.0, 30.0, 40.0])
        );
        assert_eq!(
            annotation_rect(&serde_json::json!({"rect": {"x": 1, "y": 2, "w": 30, "h": 40}})),
            Some([1.0, 2.0, 30.0, 40.0])
        );
        assert_eq!(annotation_rect(&serde_json::json!({"rect": [1, 2, 3]})), None);
        assert_eq!(annotation_rect(&serde_json::json!({"rect": "x"})), None);
    }
}
