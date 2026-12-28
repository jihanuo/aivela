//! Windows WASAPI backend (feature `wasapi`).
//!
//! What is real here:
//!
//! * **Capture** — the default microphone (or a selected one) through cpal's
//!   WASAPI shared-mode input stream. The callback copies the device buffer
//!   into a [`RawBlock`] and pushes it into a bounded queue; it never blocks,
//!   allocates nothing it can avoid and does no processing.
//! * **Reference** — WASAPI loopback of the current default *render* device
//!   (cpal opens an output device as an input stream in loopback mode). The
//!   loopback stream delivers what the system actually mixes to the speaker,
//!   including Aivela's own player; a device that consumes nothing while
//!   silent is reported as a hole and filled with *known silence* by the
//!   frontend (`GapPolicy::FillSilence`) only when configured; the default
//!   policy revokes on a render hole.
//! * **Endpoint generations** — `IMMNotificationClient` callbacks
//!   (`OnDefaultDeviceChanged`, `OnDeviceStateChanged`, `OnDeviceRemoved`)
//!   plus a periodic default-device comparison bump the input/output
//!   generation. A generation change while streaming revokes with
//!   `Fault::DeviceChanged`; recovery requires `rebind` + a fresh `start`
//!   with a newer capture epoch.
//! * **Lock / session** — `OpenInputDesktop` + the desktop name detects the
//!   lock screen (the input desktop becomes `Winlogon`); the host-provided
//!   [`SessionGuard`] is polled for authority. Either revokes with
//!   `Fault::Denied`.
//! * **DSP worker** — one thread owns the [`Frontend`], both cpal streams,
//!   the COM notifier and the lock poll; it drains the queues into
//!   `Frontend::render`/`capture`, pumps lag timeouts and shuts down cleanly
//!   on `stop` (pause streams, drop them, unregister the notifier, join).
//!
//! What is **not** verified here: nothing in this module was executed against
//! real devices in this round (no microphone/speaker authorization). It is
//! compiled with `--features wasapi` and exercised only through type checks.
//! The loopback device timestamp is cpal's `capture` instant; its mapping to
//! the monotonic clock is measured once per stream.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{self, Receiver, Sender, TryRecvError};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::Duration;

use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{FromSample, Sample, SampleFormat, SizedSample, StreamConfig};
use windows::core::PCWSTR;
use windows::Win32::Foundation::HANDLE;
use windows::Win32::Media::Audio::{
    eCapture, eRender, IMMDeviceEnumerator, IMMNotificationClient, IMMNotificationClient_Impl, MMDeviceEnumerator,
    DEVICE_STATE, EDataFlow, ERole,
};
use windows::Win32::System::Com::{CoCreateInstance, CoInitializeEx, CoUninitialize, CLSCTX_ALL, COINIT_MULTITHREADED};
use windows::Win32::System::StationsAndDesktops::{
    CloseDesktop, GetUserObjectInformationW, OpenInputDesktop, DESKTOP_READOBJECTS, UOI_NAME,
};

use crate::clock::monotonic_ns;
use crate::device::{DeviceBinding, Endpoint, RawBlock, SessionGuard};
use crate::queue::BoundedQueue;
use crate::{Config, Fault, Frontend, RevokeHandle, Sink, StreamKey};

/// One enumerated endpoint, redacted: the label is a salted process-local
/// hash, never the WASAPI id.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DeviceSummary {
    pub label: String,
    pub kind: &'static str,
    pub name: String,
    pub rate: u32,
    pub channels: u16,
    pub sample_format: &'static str,
    pub default: bool,
}

/// List the default host's endpoints. Touches the audio system (enumeration
/// only — no stream is opened, no samples are captured).
pub fn enumerate() -> Vec<DeviceSummary> {
    let host = cpal::default_host();
    let mut out = Vec::new();
    let default_in = host.default_input_device().and_then(|d| d.id().ok());
    let default_out = host.default_output_device().and_then(|d| d.id().ok());
    if let Ok(devices) = host.input_devices() {
        for d in devices {
            let Ok(id) = d.id() else { continue };
            let raw = id.to_string();
            let label = DeviceBinding::new("mic", raw).label().to_owned();
            let (rate, channels, fmt): (u32, u16, &'static str) = match d.default_input_config() {
                Ok(c) => (c.sample_rate(), c.channels(), format_name(c.sample_format())),
                Err(_) => (0, 0, "unknown"),
            };
            let name = d.description().map(|x| x.name().chars().filter(|c| !c.is_control()).take(64).collect::<String>()).unwrap_or_default();
            out.push(DeviceSummary {
                label,
                kind: "input",
                name,
                rate,
                channels,
                sample_format: fmt,
                default: default_in.as_ref().is_some_and(|x| *x == id),
            });
        }
    }
    if let Ok(devices) = host.output_devices() {
        for d in devices {
            let Ok(id) = d.id() else { continue };
            let raw = id.to_string();
            let label = DeviceBinding::new("spk", raw).label().to_owned();
            let (rate, channels, fmt): (u32, u16, &'static str) = match d.default_output_config() {
                Ok(c) => (c.sample_rate(), c.channels(), format_name(c.sample_format())),
                Err(_) => (0, 0, "unknown"),
            };
            let name = d.description().map(|x| x.name().chars().filter(|c| !c.is_control()).take(64).collect::<String>()).unwrap_or_default();
            out.push(DeviceSummary {
                label,
                kind: "output",
                name,
                rate,
                channels,
                sample_format: fmt,
                default: default_out.as_ref().is_some_and(|x| *x == id),
            });
        }
    }
    out
}

fn format_name(f: SampleFormat) -> &'static str {
    match f {
        SampleFormat::I16 => "i16",
        SampleFormat::U16 => "u16",
        SampleFormat::I32 => "i32",
        SampleFormat::U32 => "u32",
        SampleFormat::F32 => "f32",
        _ => "other",
    }
}

/// Static facts about the Windows backend, without touching a device.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BackendCapabilities {
    pub wasapi_loopback_reference: bool,
    pub endpoint_notifications: bool,
    pub lock_detection: bool,
    pub shared_mode: bool,
    pub exclusive_mode: bool,
    pub real_device_verified: bool,
    pub note: &'static str,
}

pub fn backend_capabilities() -> BackendCapabilities {
    BackendCapabilities {
        wasapi_loopback_reference: true,
        endpoint_notifications: true,
        lock_detection: true,
        shared_mode: true,
        exclusive_mode: false,
        real_device_verified: false,
        note: "compiled and type-checked; live capture not authorised in this round",
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Notify {
    DefaultChanged { input: bool },
    DeviceChanged,
}

/// COM endpoint notification client. It only forwards a coarse event to the
/// worker; raw endpoint ids are never stored or logged.
#[windows_core::implement(IMMNotificationClient)]
struct Notifier {
    tx: Sender<Notify>,
}

impl IMMNotificationClient_Impl for Notifier_Impl {
    fn OnDeviceStateChanged(&self, _id: &PCWSTR, _state: DEVICE_STATE) -> windows::core::Result<()> {
        let _ = self.tx.send(Notify::DeviceChanged);
        Ok(())
    }

    fn OnDeviceAdded(&self, _id: &PCWSTR) -> windows::core::Result<()> {
        Ok(())
    }

    fn OnDeviceRemoved(&self, _id: &PCWSTR) -> windows::core::Result<()> {
        let _ = self.tx.send(Notify::DeviceChanged);
        Ok(())
    }

    fn OnDefaultDeviceChanged(&self, flow: EDataFlow, _role: ERole, _id: &PCWSTR) -> windows::core::Result<()> {
        let input = flow == eCapture;
        let output = flow == eRender;
        if input || output {
            let _ = self.tx.send(Notify::DefaultChanged { input });
        }
        Ok(())
    }

    fn OnPropertyValueChanged(&self, _id: &PCWSTR, _key: &windows::Win32::Foundation::PROPERTYKEY) -> windows::core::Result<()> {
        Ok(())
    }
}

/// `true` while the workstation is locked: the input desktop is no longer
/// the user's `Default` desktop (it becomes `Winlogon`) or cannot be opened.
pub fn desktop_locked() -> bool {
    unsafe {
        let Ok(desk) = OpenInputDesktop(Default::default(), false, DESKTOP_READOBJECTS) else {
            return true;
        };
        let mut buf = [0u16; 128];
        let mut needed = 0u32;
        let ok = GetUserObjectInformationW(
            HANDLE(desk.0),
            UOI_NAME,
            Some(buf.as_mut_ptr() as *mut _),
            (buf.len() * 2) as u32,
            Some(&mut needed),
        )
        .is_ok();
        let _ = CloseDesktop(desk);
        if !ok {
            return true;
        }
        let len = ((needed as usize).saturating_sub(1) / 2).min(buf.len());
        let name = String::from_utf16_lossy(&buf[..len]);
        !name.eq_ignore_ascii_case("Default")
    }
}

// ------------------------------------------------------------- commands

enum Command {
    Start { nonce: Vec<u8>, capture_epoch: u64, reply: Sender<Result<StreamKey, Fault>> },
    Revoke(Fault),
    Rebind { input_epoch: u64, output_epoch: u64, reply: Sender<Result<(), Fault>> },
    Stop { reply: Sender<Result<(), Fault>> },
    Shutdown { reply: Sender<()> },
}

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
pub struct BackendStats {
    pub capture_queue_high_water: usize,
    pub reference_queue_high_water: usize,
    pub capture_dropped: u64,
    pub reference_dropped: u64,
    pub capture_buffers: u64,
    pub reference_buffers: u64,
    pub lock_polls: u64,
    pub notifications: u64,
}

#[derive(Default)]
struct SharedStats {
    capture_high: AtomicU64,
    reference_high: AtomicU64,
    capture_dropped: AtomicU64,
    reference_dropped: AtomicU64,
    capture_buffers: AtomicU64,
    reference_buffers: AtomicU64,
    lock_polls: AtomicU64,
    notifications: AtomicU64,
}

impl SharedStats {
    fn snapshot(&self) -> BackendStats {
        BackendStats {
            capture_queue_high_water: self.capture_high.load(Ordering::Relaxed) as usize,
            reference_queue_high_water: self.reference_high.load(Ordering::Relaxed) as usize,
            capture_dropped: self.capture_dropped.load(Ordering::Relaxed),
            reference_dropped: self.reference_dropped.load(Ordering::Relaxed),
            capture_buffers: self.capture_buffers.load(Ordering::Relaxed),
            reference_buffers: self.reference_buffers.load(Ordering::Relaxed),
            lock_polls: self.lock_polls.load(Ordering::Relaxed),
            notifications: self.notifications.load(Ordering::Relaxed),
        }
    }
}

/// A running Windows audio backend: the DSP worker thread plus control
/// channels. Drop stops the worker; `stop()` is idempotent.
pub struct Backend {
    cmd: Sender<Command>,
    handle: RevokeHandle,
    join: Option<JoinHandle<()>>,
    stats: Arc<SharedStats>,
    status: Arc<Mutex<BackendStatus>>,
}

#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct BackendStatus {
    pub opened: bool,
    pub streaming: bool,
    pub last_fault: Option<String>,
    pub input_label: String,
    pub output_label: String,
    pub input_rate: u32,
    pub output_rate: u32,
}

impl std::fmt::Debug for Backend {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Backend").field("status", &self.status.lock().map(|s| s.clone()).ok()).finish()
    }
}

impl Backend {
    /// Open the backend: spawn the worker, which initialises COM, opens the
    /// capture stream and the loopback reference stream, and returns once
    /// both streams exist. The frontend is created with `config`; the device
    /// rates are overwritten from the opened endpoints.
    pub fn open(
        config: Config,
        sink: Box<dyn Sink>,
        guard: Box<dyn SessionGuard>,
        gap_policy: crate::GapPolicy,
    ) -> Result<Backend, Fault> {
        let (cmd_tx, cmd_rx) = mpsc::channel();
        let (ready_tx, ready_rx) = mpsc::channel::<Result<BackendStatus, Fault>>();
        let handle = RevokeHandle::default();
        let stats = Arc::new(SharedStats::default());
        let status = Arc::new(Mutex::new(BackendStatus::default()));
        let worker = WorkerCtx {
            frontend: None,
            cmd_rx,
            guard,
            handle: handle.clone(),
            stats: stats.clone(),
            status: status.clone(),
            capture_q: Arc::new(BoundedQueue::with_capacity(64)),
            render_q: Arc::new(BoundedQueue::with_capacity(64)),
            notify_rx: None,
            capture_stream: None,
            render_stream: None,
            input_binding: None,
            output_binding: None,
            config,
            gap_policy,
            initialized: false,
        };
        let join = thread::Builder::new()
            .name("p4-audio-dsp".into())
            .spawn(move || worker.run(sink, ready_tx))
            .map_err(|e| Fault::Unsupported(format!("cannot spawn audio worker: {e}")))?;
        match ready_rx.recv() {
            Ok(Ok(_)) => Ok(Backend { cmd: cmd_tx, handle, join: Some(join), stats, status }),
            Ok(Err(e)) => {
                let _ = join.join();
                Err(e)
            }
            Err(_) => {
                let _ = join.join();
                Err(Fault::Unsupported("audio worker exited during open".into()))
            }
        }
    }

    pub fn start(&self, nonce: &[u8], capture_epoch: u64) -> Result<StreamKey, Fault> {
        let (tx, rx) = mpsc::channel();
        self.cmd.send(Command::Start { nonce: nonce.to_vec(), capture_epoch, reply: tx }).map_err(|_| Fault::Unsupported("worker gone".into()))?;
        rx.recv_timeout(Duration::from_secs(2)).map_err(|_| Fault::Unsupported("worker did not answer start".into()))?
    }

    pub fn revoke(&self, reason: Fault) {
        let _ = self.cmd.send(Command::Revoke(reason));
    }

    pub fn handle(&self) -> RevokeHandle {
        self.handle.clone()
    }

    pub fn rebind(&self, input_epoch: u64, output_epoch: u64) -> Result<(), Fault> {
        let (tx, rx) = mpsc::channel();
        self.cmd.send(Command::Rebind { input_epoch, output_epoch, reply: tx }).map_err(|_| Fault::Unsupported("worker gone".into()))?;
        rx.recv_timeout(Duration::from_secs(2)).map_err(|_| Fault::Unsupported("worker did not answer rebind".into()))?
    }

    pub fn stats(&self) -> BackendStats {
        self.stats.snapshot()
    }

    pub fn status(&self) -> BackendStatus {
        self.status.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    /// Stop capturing, close both streams and join the worker. Idempotent;
    /// a second call returns `Ok(())` at once.
    pub fn stop(&mut self) -> Result<(), Fault> {
        let Some(join) = self.join.take() else { return Ok(()) };
        let (tx, rx) = mpsc::channel();
        let _ = self.cmd.send(Command::Stop { reply: tx });
        let _ = rx.recv_timeout(Duration::from_secs(5));
        let (tx2, rx2) = mpsc::channel();
        let _ = self.cmd.send(Command::Shutdown { reply: tx2 });
        let _ = rx2.recv_timeout(Duration::from_secs(5));
        let _ = join.join();
        Ok(())
    }
}

impl Drop for Backend {
    fn drop(&mut self) {
        let _ = self.stop();
    }
}

// --------------------------------------------------------------- worker

struct WorkerCtx {
    frontend: Option<Frontend>,
    cmd_rx: Receiver<Command>,
    guard: Box<dyn SessionGuard>,
    handle: RevokeHandle,
    stats: Arc<SharedStats>,
    status: Arc<Mutex<BackendStatus>>,
    capture_q: Arc<BoundedQueue<RawBlock>>,
    render_q: Arc<BoundedQueue<RawBlock>>,
    notify_rx: Option<Receiver<Notify>>,
    capture_stream: Option<cpal::Stream>,
    render_stream: Option<cpal::Stream>,
    input_binding: Option<DeviceBinding>,
    output_binding: Option<DeviceBinding>,
    config: Config,
    gap_policy: crate::GapPolicy,
    initialized: bool,
}

struct StreamClock {
    /// monotonic_ns − stream.now() measured at stream creation.
    offset_ns: i128,
}

impl StreamClock {
    fn new(stream: &cpal::Stream) -> Self {
        let now = stream.now().as_nanos() as i128;
        let mono = monotonic_ns() as i128;
        StreamClock { offset_ns: mono - now }
    }

    fn to_ns(&self, instant: cpal::StreamInstant) -> u64 {
        let v = instant.as_nanos() as i128 + self.offset_ns;
        v.max(0) as u64
    }
}

fn f32_mono<T>(data: &[T], channels: u16) -> Vec<f32>
where
    T: Sample,
    f32: FromSample<T>,
{
    let ch = channels.max(1) as usize;
    data.chunks(ch)
        .map(|frame| {
            let sum: f32 = frame.iter().map(|&s| f32::from_sample(s)).sum();
            sum / frame.len() as f32
        })
        .collect()
}

fn build_capture<T>(
    device: &cpal::Device,
    config: &StreamConfig,
    queue: Arc<BoundedQueue<RawBlock>>,
    clock: Arc<Mutex<Option<StreamClock>>>,
    first_sample: Arc<AtomicU64>,
    failed: Arc<AtomicU64>,
    stats: Arc<SharedStats>,
) -> Result<cpal::Stream, String>
where
    T: SizedSample + Send + 'static,
    f32: FromSample<T>,
{
    let channels = config.channels;
    let rate = config.sample_rate;
    let err_fn = move |_e: cpal::Error| {
        failed.fetch_add(1, Ordering::Relaxed);
    };
    let q = queue.clone();
    let st = stats.clone();
    device
        .build_input_stream::<T, _, _>(
            *config,
            move |data: &[T], info: &cpal::InputCallbackInfo| {
                if data.is_empty() {
                    return;
                }
                let frames = (data.len() / channels.max(1) as usize) as u64;
                let first = first_sample.fetch_add(frames, Ordering::Relaxed);
                let offset = clock.lock().unwrap_or_else(|e| e.into_inner()).as_ref().map(|c| c.to_ns(info.timestamp().capture));
                let t_ns = offset.unwrap_or_else(monotonic_ns);
                let pcm = f32_mono(data, channels);
                st.capture_buffers.fetch_add(1, Ordering::Relaxed);
                // Callback contract: only enqueue; a full queue drops and counts.
                if q.push(RawBlock { first_sample: first, t_ns, rate, channels, pcm, known_silence: false }).is_err() {
                    st.capture_dropped.fetch_add(1, Ordering::Relaxed);
                }
                let hw = q.high_water_mark() as u64;
                if hw > st.capture_high.load(Ordering::Relaxed) {
                    st.capture_high.store(hw, Ordering::Relaxed);
                }
            },
            err_fn,
            None,
        )
        .map_err(|e| format!("capture stream: {e}"))
}

fn build_loopback<T>(
    device: &cpal::Device,
    config: &StreamConfig,
    queue: Arc<BoundedQueue<RawBlock>>,
    clock: Arc<Mutex<Option<StreamClock>>>,
    first_sample: Arc<AtomicU64>,
    failed: Arc<AtomicU64>,
    stats: Arc<SharedStats>,
) -> Result<cpal::Stream, String>
where
    T: SizedSample + Send + 'static,
    f32: FromSample<T>,
{
    let channels = config.channels;
    let rate = config.sample_rate;
    let err_fn = move |_e: cpal::Error| {
        failed.fetch_add(1, Ordering::Relaxed);
    };
    let q = queue.clone();
    let st = stats.clone();
    device
        .build_input_stream::<T, _, _>(
            *config,
            move |data: &[T], info: &cpal::InputCallbackInfo| {
                if data.is_empty() {
                    return;
                }
                let frames = (data.len() / channels.max(1) as usize) as u64;
                let first = first_sample.fetch_add(frames, Ordering::Relaxed);
                let offset = clock.lock().unwrap_or_else(|e| e.into_inner()).as_ref().map(|c| c.to_ns(info.timestamp().capture));
                let t_ns = offset.unwrap_or_else(monotonic_ns);
                let pcm = f32_mono(data, channels);
                st.reference_buffers.fetch_add(1, Ordering::Relaxed);
                if q.push(RawBlock { first_sample: first, t_ns, rate, channels, pcm, known_silence: false }).is_err() {
                    st.reference_dropped.fetch_add(1, Ordering::Relaxed);
                }
                let hw = q.high_water_mark() as u64;
                if hw > st.reference_high.load(Ordering::Relaxed) {
                    st.reference_high.store(hw, Ordering::Relaxed);
                }
            },
            err_fn,
            None,
        )
        .map_err(|e| format!("loopback stream: {e}"))
}

fn default_ids() -> (Option<String>, Option<String>) {
    let host = cpal::default_host();
    let input = host.default_input_device().and_then(|d| d.id().ok()).map(|id| id.to_string());
    let output = host.default_output_device().and_then(|d| d.id().ok()).map(|id| id.to_string());
    (input, output)
}

impl WorkerCtx {
    fn run(mut self, sink: Box<dyn Sink>, ready: Sender<Result<BackendStatus, Fault>>) {
        // COM for the notifier, MTA so the callbacks arrive on a COM thread.
        let com = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) };
        // The COM notification client is not `Send`, so it lives on this
        // thread only and never inside the worker state.
        let mut notifier: Option<IMMNotificationClient> = None;
        let opened = self.open_streams(sink, &mut notifier);
        match opened {
            Ok(status) => {
                self.initialized = true;
                let _ = ready.send(Ok(status));
            }
            Err(e) => {
                let _ = ready.send(Err(e));
                self.shutdown(&mut notifier);
                if com.is_ok() {
                    unsafe { CoUninitialize() };
                }
                return;
            }
        }
        let mut last_lock_poll = std::time::Instant::now();
        let mut last_id_poll = std::time::Instant::now();
        let mut shutdown = false;
        while !shutdown {
            // Commands.
            loop {
                match self.cmd_rx.try_recv() {
                    Ok(Command::Start { nonce, capture_epoch, reply }) => {
                        let res = self.start(&nonce, capture_epoch);
                        let _ = reply.send(res);
                    }
                    Ok(Command::Revoke(reason)) => self.revoke(reason),
                    Ok(Command::Rebind { input_epoch, output_epoch, reply }) => {
                        let res = match self.frontend.as_mut() {
                            Some(f) => f.rebind(input_epoch, output_epoch, self.config.device_in_rate, self.config.device_out_rate),
                            None => Err(Fault::NotStarted),
                        };
                        let _ = reply.send(res);
                    }
                    Ok(Command::Stop { reply }) => {
                        self.stop_streams(&mut notifier);
                        let _ = reply.send(Ok(()));
                    }
                    Ok(Command::Shutdown { reply }) => {
                        self.stop_streams(&mut notifier);
                        let _ = reply.send(());
                        shutdown = true;
                    }
                    Err(TryRecvError::Empty) => break,
                    Err(TryRecvError::Disconnected) => {
                        shutdown = true;
                        break;
                    }
                }
            }
            if shutdown {
                break;
            }
            self.drain_queues();
            // Session authority and lock screen.
            if self.frontend.as_ref().is_some_and(Frontend::is_streaming) {
                if !self.guard.authorized() {
                    self.revoke(Fault::Denied("session no longer authorised".into()));
                } else if last_lock_poll.elapsed() >= Duration::from_millis(100) {
                    last_lock_poll = std::time::Instant::now();
                    self.stats.lock_polls.fetch_add(1, Ordering::Relaxed);
                    if desktop_locked() {
                        self.revoke(Fault::Denied("workstation locked".into()));
                    }
                }
            }
            // Fallback default-device comparison (covers missed notifications).
            if last_id_poll.elapsed() >= Duration::from_millis(250) {
                last_id_poll = std::time::Instant::now();
                self.check_default_devices();
            }
            // Overflow counters from the callbacks.
            let dropped_c = self.capture_q.dropped();
            let dropped_r = self.render_q.dropped();
            if dropped_c > 0 || dropped_r > 0 {
                if self.frontend.as_ref().is_some_and(Frontend::is_streaming) {
                    self.revoke(Fault::Overflow { dropped: dropped_c + dropped_r });
                }
            }
            if let Some(f) = self.frontend.as_mut() {
                let _ = f.pump();
            }
            thread::sleep(Duration::from_millis(2));
        }
        self.shutdown(&mut notifier);
        if com.is_ok() {
            unsafe { CoUninitialize() };
        }
    }

    fn open_streams(&mut self, sink: Box<dyn Sink>, notifier_slot: &mut Option<IMMNotificationClient>) -> Result<BackendStatus, Fault> {
        let host = cpal::default_host();
        let input = host.default_input_device().ok_or_else(|| Fault::Denied("no default microphone".into()))?;
        let output = host.default_output_device().ok_or_else(|| Fault::ReferenceLost("no default speaker".into()))?;
        let input_id = input.id().map_err(|e| Fault::Denied(format!("microphone id: {e}")))?.to_string();
        let output_id = output.id().map_err(|e| Fault::ReferenceLost(format!("speaker id: {e}")))?.to_string();
        let in_cfg = input.default_input_config().map_err(|e| Fault::Denied(format!("microphone format: {e}")))?;
        let out_cfg = output.default_output_config().map_err(|e| Fault::ReferenceLost(format!("speaker format: {e}")))?;
        let in_stream_cfg: StreamConfig = in_cfg.config();
        let out_stream_cfg: StreamConfig = out_cfg.config();
        self.config.device_in_rate = in_stream_cfg.sample_rate;
        self.config.device_out_rate = out_stream_cfg.sample_rate;
        self.config.reference_gap_policy = self.gap_policy;
        self.config.validate()?;
        self.input_binding = Some(DeviceBinding::new("mic", input_id));
        self.output_binding = Some(DeviceBinding::new("spk", output_id));

        let in_clock = Arc::new(Mutex::new(None::<StreamClock>));
        let out_clock = Arc::new(Mutex::new(None::<StreamClock>));
        let in_first = Arc::new(AtomicU64::new(0));
        let out_first = Arc::new(AtomicU64::new(0));
        let in_failed = Arc::new(AtomicU64::new(0));
        let out_failed = Arc::new(AtomicU64::new(0));

        let capture_stream = match in_cfg.sample_format() {
            SampleFormat::F32 => build_capture::<f32>(&input, &in_stream_cfg, self.capture_q.clone(), in_clock.clone(), in_first.clone(), in_failed.clone(), self.stats.clone()),
            SampleFormat::I16 => build_capture::<i16>(&input, &in_stream_cfg, self.capture_q.clone(), in_clock.clone(), in_first.clone(), in_failed.clone(), self.stats.clone()),
            SampleFormat::U16 => build_capture::<u16>(&input, &in_stream_cfg, self.capture_q.clone(), in_clock.clone(), in_first.clone(), in_failed.clone(), self.stats.clone()),
            SampleFormat::I32 => build_capture::<i32>(&input, &in_stream_cfg, self.capture_q.clone(), in_clock.clone(), in_first.clone(), in_failed.clone(), self.stats.clone()),
            SampleFormat::U32 => build_capture::<u32>(&input, &in_stream_cfg, self.capture_q.clone(), in_clock.clone(), in_first.clone(), in_failed.clone(), self.stats.clone()),
            other => Err(format!("unsupported microphone sample format {other:?}")),
        }
        .map_err(|e| Fault::Unsupported(e))?;
        let render_stream = match out_cfg.sample_format() {
            SampleFormat::F32 => build_loopback::<f32>(&output, &out_stream_cfg, self.render_q.clone(), out_clock.clone(), out_first.clone(), out_failed.clone(), self.stats.clone()),
            SampleFormat::I16 => build_loopback::<i16>(&output, &out_stream_cfg, self.render_q.clone(), out_clock.clone(), out_first.clone(), out_failed.clone(), self.stats.clone()),
            SampleFormat::U16 => build_loopback::<u16>(&output, &out_stream_cfg, self.render_q.clone(), out_clock.clone(), out_first.clone(), out_failed.clone(), self.stats.clone()),
            SampleFormat::I32 => build_loopback::<i32>(&output, &out_stream_cfg, self.render_q.clone(), out_clock.clone(), out_first.clone(), out_failed.clone(), self.stats.clone()),
            SampleFormat::U32 => build_loopback::<u32>(&output, &out_stream_cfg, self.render_q.clone(), out_clock.clone(), out_first.clone(), out_failed.clone(), self.stats.clone()),
            other => Err(format!("unsupported speaker sample format {other:?}")),
        }
        .map_err(|e| Fault::Unsupported(e))?;
        capture_stream.play().map_err(|e| Fault::Unsupported(format!("start capture: {e}")))?;
        render_stream.play().map_err(|e| Fault::Unsupported(format!("start loopback: {e}")))?;
        *in_clock.lock().unwrap_or_else(|e| e.into_inner()) = Some(StreamClock::new(&capture_stream));
        *out_clock.lock().unwrap_or_else(|e| e.into_inner()) = Some(StreamClock::new(&render_stream));
        self.capture_stream = Some(capture_stream);
        self.render_stream = Some(render_stream);

        // Endpoint notifications.
        let (tx, rx) = mpsc::channel();
        self.notify_rx = Some(rx);
        match unsafe { CoCreateInstance::<_, IMMDeviceEnumerator>(&MMDeviceEnumerator, None, CLSCTX_ALL) } {
            Ok(enumerator) => {
                let notifier: IMMNotificationClient = Notifier { tx }.into();
                if let Err(e) = unsafe { enumerator.RegisterEndpointNotificationCallback(&notifier) } {
                    // Polling still covers default-device changes.
                    let _ = e;
                } else {
                    *notifier_slot = Some(notifier);
                }
            }
            Err(_) => {}
        }

        let frontend = Frontend::open_with_clock(self.config.clone(), sink, Box::new(crate::SystemClock))?;
        self.frontend = Some(frontend);
        let status = BackendStatus {
            opened: true,
            streaming: false,
            last_fault: None,
            input_label: self.input_binding.as_ref().map(|b| b.label().to_owned()).unwrap_or_default(),
            output_label: self.output_binding.as_ref().map(|b| b.label().to_owned()).unwrap_or_default(),
            input_rate: self.config.device_in_rate,
            output_rate: self.config.device_out_rate,
        };
        *self.status.lock().unwrap_or_else(|e| e.into_inner()) = status.clone();
        Ok(status)
    }

    fn start(&mut self, nonce: &[u8], capture_epoch: u64) -> Result<StreamKey, Fault> {
        let Some(f) = self.frontend.as_mut() else { return Err(Fault::NotStarted) };
        if !self.guard.authorized() {
            return Err(Fault::Denied("session not authorised".into()));
        }
        let key = f.start(nonce, capture_epoch)?;
        let mut st = self.status.lock().unwrap_or_else(|e| e.into_inner());
        st.streaming = true;
        st.last_fault = None;
        Ok(key)
    }

    fn revoke(&mut self, reason: Fault) {
        if let Some(f) = self.frontend.as_mut() {
            f.revoke(reason.clone());
        }
        self.handle.revoke(reason.clone());
        let mut st = self.status.lock().unwrap_or_else(|e| e.into_inner());
        st.streaming = false;
        st.last_fault = Some(reason.code().to_owned());
    }

    fn drain_queues(&mut self) {
        let Some(f) = self.frontend.as_mut() else { return };
        if !f.is_streaming() {
            // Discard stale buffers while idle so the next stream starts clean.
            self.capture_q.clear();
            self.render_q.clear();
            return;
        }
        while let Some(block) = self.render_q.pop() {
            let _ = f.render(crate::RenderBlock {
                device_epoch: f.config().output_epoch,
                first_sample: block.first_sample,
                t_ns: block.t_ns,
                rate: block.rate,
                channels: block.channels,
                state: if block.known_silence { crate::RenderState::KnownSilence } else { crate::RenderState::Data },
                pcm: &block.pcm,
            });
        }
        while let Some(block) = self.capture_q.pop() {
            let _ = f.capture(crate::InputBlock {
                device_epoch: f.config().input_epoch,
                first_sample: block.first_sample,
                t_ns: block.t_ns,
                rate: block.rate,
                channels: block.channels,
                pcm: &block.pcm,
            });
        }
    }

    fn check_default_devices(&mut self) {
        let (input_id, output_id) = default_ids();
        let mut changed = None;
        if let (Some(binding), Some(id)) = (self.input_binding.as_ref(), input_id.as_deref()) {
            if !binding.matches(id) {
                changed = Some(Endpoint::Input);
            }
        }
        if let (Some(binding), Some(id)) = (self.output_binding.as_ref(), output_id.as_deref()) {
            if !binding.matches(id) {
                changed = Some(Endpoint::Output);
            }
        }
        if let Some(which) = changed {
            if self.frontend.as_ref().is_some_and(Frontend::is_streaming) {
                self.revoke(Fault::DeviceChanged(format!("default {} endpoint changed", which.as_str())));
            }
        }
        // Drain notifications (they carry no ids, only the fact of a change).
        if let Some(rx) = self.notify_rx.take() {
            let mut changed = false;
            loop {
                match rx.try_recv() {
                    Ok(_) => changed = true,
                    Err(TryRecvError::Empty) => break,
                    Err(TryRecvError::Disconnected) => break,
                }
            }
            self.notify_rx = Some(rx);
            if changed {
                self.stats.notifications.fetch_add(1, Ordering::Relaxed);
                if self.frontend.as_ref().is_some_and(Frontend::is_streaming) {
                    self.revoke(Fault::DeviceChanged("endpoint notification".into()));
                }
            }
        }
    }

    fn stop_streams(&mut self, notifier_slot: &mut Option<IMMNotificationClient>) {
        if let Some(f) = self.frontend.as_mut() {
            let _ = f.stop();
        }
        if let Some(s) = self.capture_stream.take() {
            let _ = s.pause();
            drop(s);
        }
        if let Some(s) = self.render_stream.take() {
            let _ = s.pause();
            drop(s);
        }
        if let Some(notifier) = notifier_slot.take() {
            if let Ok(enumerator) = unsafe { CoCreateInstance::<_, IMMDeviceEnumerator>(&MMDeviceEnumerator, None, CLSCTX_ALL) } {
                let _ = unsafe { enumerator.UnregisterEndpointNotificationCallback(&notifier) };
            }
        }
        self.capture_q.clear();
        self.render_q.clear();
        let mut st = self.status.lock().unwrap_or_else(|e| e.into_inner());
        st.streaming = false;
    }

    fn shutdown(&mut self, notifier_slot: &mut Option<IMMNotificationClient>) {
        self.stop_streams(notifier_slot);
        self.frontend = None;
    }
}
