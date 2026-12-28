//! V3.5 P4 group C — Windows physical input provenance, display topology and
//! signed virtual-desktop coordinate conversion (interface P4.1).
//!
//! What this crate guarantees, and what it does not:
//!
//! * **Provenance.** [`classify`] labels every input event `Physical`,
//!   `OwnInjected`, `ForeignInjected` or `Unknown`. `OwnInjected` needs all
//!   three of: a trusted host dispatch record ([`OwnDispatchLog`], one-time
//!   match), the OS injected flag, and the matching action/tag/window. A
//!   copied tag, a lone injected bit or mere time proximity is not enough.
//!   Foreign injection and uncertain events are conservative: the mainline
//!   blocks on them and they never count as human samples.
//! * **Privacy.** Events carry no typed characters, clipboard, window titles,
//!   control contents, raw coordinates, tokens or paths. `InputSample`
//!   carries a pixel point only in memory for local conversion; P4.1 lines
//!   emit `kind`, anonymous category, button, repeat and modifier bits only.
//!   [`validate_line`] rejects lines that would carry forbidden keys or
//!   private path fragments, so the same code that emits evidence proves it
//!   is redacted.
//! * **Geometry.** [`Topology`] uses signed virtual-desktop physical pixels,
//!   half-open rectangles, per-axis effective DPI and one final rounding step.
//!   Gaps, stale epochs, unknown monitors and ambiguous anchors are errors;
//!   nothing is clamped to a nearest screen. Cross-screen targets pick the
//!   monitor by a specified [`Anchor`]. For the mainline, local coordinate
//!   conversion is always monitor-local: window client origin and WebView
//!   zoom stay in the mainline and are never applied a second time.
//! * **Delivery.** [`queue::InputQueue`] coalesces moves (keeping the first
//!   valid move timestamp), never silently drops critical events and latches
//!   an immediate independent `Overflow` signal on saturation.
//!   [`queue::HookSink`] only timestamps with a monotonic clock, updates
//!   atomics and enqueues without blocking.
//! * **Boundary.** This crate installs no hook by default and never injects
//!   input. The mainline keeps its existing physical input channel and
//!   `input.takeover`, and keeps Esc / freeze / resume decisions. The probe
//!   installs hooks only with explicit `--live --allow-live --seconds N`.
//!
//! `INTEGRATION.md` in the package root describes the mainline wiring, the
//! fields the existing `UserEvent` lost, and how lock screen, sign-out,
//! session switch, hook loss and display hotplug invalidate old anchors.

pub mod classify;
pub mod geometry;
pub mod json;
pub mod queue;

pub use classify::{
    Button, Classifier, DispatchKind, EscEvent, EscTracker, EVENT_TAG, InputSample, InputSource, KeyBits,
    Modifiers, OwnDispatch, OwnDispatchLog, RawInput, RawKind, SampleKind, VK_ESCAPE, classify,
    DEFAULT_OWN_WINDOW_NS,
};
pub use geometry::{
    Anchor, GeometryError, Monitor, MonitorId, PointDip, PointPx, RectPx, Rotation, Topology, TopologyStore,
};
pub use queue::{HookSink, InputQueue, MonoClock, PushOutcome, QueueStats};

use std::fmt;
use std::fs::File;
use std::io::{self, Write};
use std::path::Path;

use crate::json::Json;

/// Cross-group data contract version this producer emits.
pub const SCHEMA: &str = "p4.1";
/// Producer letter of this package.
pub const PRODUCER: &str = "C";
/// Events this producer owns. The mainline alone owns decision events such as
/// `local.blocked`, `gateway.blocked` and `resume.checked`.
pub const EVENTS: [&str; 3] = ["input.physical", "input.classified", "display.changed"];

// ------------------------------------------------------------------ faults

/// Monitor-level fault surfaced to the mainline. Geometry faults carry the
/// specific [`GeometryError`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Fault {
    /// Bounded queue saturated. The mainline must stop trusting subsequent
    /// input and block / freeze until an explicit recovery.
    QueueOverflow { dropped_moves: u64, evicted_moves: u64 },
    /// The hook thread died; Esc twice can no longer be seen (fail-safe).
    HookLost,
    /// A conversion or anchor referenced a stale display epoch.
    StaleTopology { requested: u64, current: u64 },
    Geometry(GeometryError),
    /// A sample carried a timestamp earlier than the last one seen.
    NonMonotonicTime { last_ns: u64, seen_ns: u64 },
}

impl fmt::Display for Fault {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Fault::QueueOverflow {
                dropped_moves,
                evicted_moves,
            } => write!(f, "input queue overflow (dropped moves {dropped_moves}, evicted moves {evicted_moves})"),
            Fault::HookLost => write!(f, "input hooks lost"),
            Fault::StaleTopology { requested, current } => {
                write!(f, "stale display epoch {requested} (current {current})")
            }
            Fault::Geometry(e) => write!(f, "geometry: {e}"),
            Fault::NonMonotonicTime { last_ns, seen_ns } => {
                write!(f, "non-monotonic time: {seen_ns} < {last_ns}")
            }
        }
    }
}

impl std::error::Error for Fault {}

impl From<GeometryError> for Fault {
    fn from(e: GeometryError) -> Self {
        match e {
            GeometryError::EpochMismatch { requested, current } => Fault::StaleTopology { requested, current },
            other => Fault::Geometry(other),
        }
    }
}

// ------------------------------------------------------------------ P4.1 events

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Level {
    L1,
    L2,
    L3,
    L4,
}

impl Level {
    pub fn as_str(self) -> &'static str {
        match self {
            Level::L1 => "L1",
            Level::L2 => "L2",
            Level::L3 => "L3",
            Level::L4 => "L4",
        }
    }

    pub fn parse(s: &str) -> Option<Level> {
        match s {
            "L1" => Some(Level::L1),
            "L2" => Some(Level::L2),
            "L3" => Some(Level::L3),
            "L4" => Some(Level::L4),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EventSource {
    Physical,
    Synthetic,
    Replay,
    Process,
    Model,
    Oracle,
}

impl EventSource {
    pub fn as_str(self) -> &'static str {
        match self {
            EventSource::Physical => "physical",
            EventSource::Synthetic => "synthetic",
            EventSource::Replay => "replay",
            EventSource::Process => "process",
            EventSource::Model => "model",
            EventSource::Oracle => "oracle",
        }
    }
}

/// Identity of one run. Upstream identifiers the producer does not have are
/// `None` and written as `null`; they are never guessed or bound to the
/// nearest task.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EventMeta {
    pub run_id: String,
    pub session_id: Option<String>,
    pub turn_id: Option<String>,
    pub task_id: Option<String>,
    pub attempt_id: Option<String>,
    pub revision: u64,
    pub capture_epoch: Option<u64>,
    pub clock_id: String,
    pub error_ns: Option<u64>,
    pub level: Level,
    pub source: EventSource,
}

impl EventMeta {
    pub fn new(run_id: impl Into<String>, clock_id: impl Into<String>, level: Level, source: EventSource) -> Self {
        EventMeta {
            run_id: run_id.into(),
            session_id: None,
            turn_id: None,
            task_id: None,
            attempt_id: None,
            revision: 0,
            capture_epoch: None,
            clock_id: clock_id.into(),
            error_ns: None,
            level,
            source,
        }
    }

    pub fn session(mut self, id: impl Into<String>) -> Self {
        self.session_id = Some(id.into());
        self
    }

    pub fn turn(mut self, id: impl Into<String>) -> Self {
        self.turn_id = Some(id.into());
        self
    }

    pub fn task(mut self, id: impl Into<String>) -> Self {
        self.task_id = Some(id.into());
        self
    }

    pub fn attempt(mut self, id: impl Into<String>) -> Self {
        self.attempt_id = Some(id.into());
        self
    }

    pub fn revision(mut self, revision: u64) -> Self {
        self.revision = revision;
        self
    }

    pub fn capture_epoch(mut self, epoch: u64) -> Self {
        self.capture_epoch = Some(epoch);
        self
    }

    pub fn error_ns(mut self, error_ns: u64) -> Self {
        self.error_ns = Some(error_ns);
        self
    }
}

/// One emitted JSONL line plus its non-content metadata.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EventRecord {
    pub seq: u64,
    pub event: String,
    pub line: String,
}

/// Single-writer P4.1 event stream. One stream = one producer, one file; seq
/// starts at 1 and increments for every emitted line. Restart = new run id.
#[derive(Debug, Clone)]
pub struct EventStream {
    meta: EventMeta,
    next_seq: u64,
}

impl EventStream {
    pub fn new(meta: EventMeta) -> Self {
        EventStream { meta, next_seq: 1 }
    }

    pub fn meta(&self) -> &EventMeta {
        &self.meta
    }

    pub fn next_seq(&self) -> u64 {
        self.next_seq
    }

    /// Emit the P4.1 representation of one classified sample. Raw points are
    /// never included; only the anonymous category, kind and modifiers are.
    pub fn push_sample(&mut self, sample: &InputSample) -> EventRecord {
        let (event, result, category) = event_of(sample);
        let mut extra: Vec<(&str, Json)> = Vec::new();
        extra.push(("sample_id", Json::Str(format!("s{}", sample.seq))));
        if let Some(action_id) = sample.action_id {
            extra.push(("action_id", Json::Int(action_id as i64)));
        }
        if event != "display.changed" {
            extra.push(("category", Json::Str(category.to_string())));
            extra.push(("kind", Json::Str(sample.kind.as_str().to_string())));
            if let Some(b) = sample.button {
                extra.push(("button", Json::Str(b.as_str().to_string())));
            }
            if sample.kind.is_key() {
                extra.push(("repeat", Json::Bool(sample.repeat)));
                extra.push(("modifiers", Json::Int(sample.modifiers.bits() as i64)));
            }
            match sample.kind {
                SampleKind::HookLost => extra.push(("reason", Json::Str("hook_lost".into()))),
                SampleKind::Overflow => extra.push(("reason", Json::Str("queue_overflow".into()))),
                _ => {}
            }
        } else {
            extra.push(("kind", Json::Str(sample.kind.as_str().to_string())));
            extra.push(("reason", Json::Str("topology_changed".into())));
        }
        self.emit(event, result, sample.t_ns, sample.display_epoch, &extra)
    }

    /// Emit `display.changed` with anonymous topology summary (epoch, monitor
    /// count, non-reversible digest; never raw rectangles).
    pub fn push_display_changed(&mut self, t_ns: u64, topology: &Topology, reason: &str) -> EventRecord {
        let extra: Vec<(&str, Json)> = vec![
            ("sample_id", Json::Str(format!("display{}", topology.epoch))),
            ("kind", Json::Str("topology_changed".into())),
            ("monitor_count", Json::Int(topology.monitors.len() as i64)),
            ("topology_digest", Json::Str(format!("{:016x}", topology.digest()))),
            ("reason", Json::Str(reason.to_string())),
        ];
        self.emit(
            "display.changed",
            "ok",
            t_ns,
            topology.epoch,
            &extra,
        )
    }

    /// Emit a fault as an anonymous classified event. No coordinates or
    /// kernel fields are included.
    pub fn push_fault(&mut self, fault: &Fault, t_ns: u64, display_epoch: u64) -> EventRecord {
        let (event, result, kind, reason) = match fault {
            Fault::QueueOverflow { .. } => ("input.classified", "failed", "overflow", "queue_overflow"),
            Fault::HookLost => ("input.classified", "failed", "hook_lost", "hook_lost"),
            Fault::NonMonotonicTime { .. } => ("input.classified", "failed", "non_monotonic", "non_monotonic_time"),
            Fault::StaleTopology { .. } => ("input.classified", "failed", "topology_stale", "stale_topology"),
            Fault::Geometry(_) => ("input.classified", "failed", "geometry_error", "geometry_error"),
        };
        let extra: Vec<(&str, Json)> = vec![
            ("category", Json::Str("unknown".into())),
            ("kind", Json::Str(kind.into())),
            ("reason", Json::Str(reason.into())),
        ];
        self.emit(event, result, t_ns, display_epoch, &extra)
    }

    fn emit(
        &mut self,
        event: &str,
        result: &str,
        t_ns: u64,
        display_epoch: u64,
        extra: &[(&str, Json)],
    ) -> EventRecord {
        let seq = self.next_seq;
        self.next_seq += 1;
        let line = render_line(&self.meta, seq, event, result, t_ns, display_epoch, extra);
        EventRecord {
            seq,
            event: event.to_string(),
            line,
        }
    }
}

fn event_of(sample: &InputSample) -> (&'static str, &'static str, &'static str) {
    match sample.kind {
        SampleKind::TopologyChanged => ("display.changed", "ok", "unknown"),
        SampleKind::HookLost => ("input.classified", "failed", "unknown"),
        SampleKind::Overflow => ("input.classified", "failed", "unknown"),
        _ => match sample.source {
            InputSource::Physical => ("input.physical", "ok", "physical"),
            InputSource::OwnInjected => ("input.classified", "ok", "own_injected"),
            InputSource::ForeignInjected => ("input.classified", "blocked", "foreign_injected"),
            InputSource::Unknown => ("input.classified", "unknown", "unknown"),
        },
    }
}

fn opt_str(v: &Option<String>) -> Json {
    match v {
        Some(s) => Json::Str(s.clone()),
        None => Json::Null,
    }
}

fn opt_u64(v: Option<u64>) -> Json {
    match v {
        Some(n) => Json::Int(n.min(i64::MAX as u64) as i64),
        None => Json::Null,
    }
}

fn render_line(
    meta: &EventMeta,
    seq: u64,
    event: &str,
    result: &str,
    t_ns: u64,
    display_epoch: u64,
    extra: &[(&str, Json)],
) -> String {
    let mut pairs: Vec<(String, Json)> = vec![
        ("schema".into(), Json::Str(SCHEMA.into())),
        ("producer".into(), Json::Str(PRODUCER.into())),
        ("run_id".into(), Json::Str(meta.run_id.clone())),
        ("session_id".into(), opt_str(&meta.session_id)),
        ("turn_id".into(), opt_str(&meta.turn_id)),
        ("task_id".into(), opt_str(&meta.task_id)),
        ("attempt_id".into(), opt_str(&meta.attempt_id)),
        ("revision".into(), Json::Int(meta.revision.min(i64::MAX as u64) as i64)),
        ("capture_epoch".into(), opt_u64(meta.capture_epoch)),
        ("display_epoch".into(), Json::Int(display_epoch.min(i64::MAX as u64) as i64)),
        ("seq".into(), Json::Int(seq.min(i64::MAX as u64) as i64)),
        ("event".into(), Json::Str(event.into())),
        ("clock_id".into(), Json::Str(meta.clock_id.clone())),
        ("t_ns".into(), Json::Int(t_ns.min(i64::MAX as u64) as i64)),
        ("error_ns".into(), opt_u64(meta.error_ns)),
        ("level".into(), Json::Str(meta.level.as_str().into())),
        ("source".into(), Json::Str(meta.source.as_str().into())),
        ("result".into(), Json::Str(result.into())),
    ];
    for (k, v) in extra {
        pairs.push(((*k).to_string(), v.clone()));
    }
    Json::Obj(pairs).to_string()
}

/// Append one single-writer JSONL file (create/truncate). Each record is one
/// UTF-8 line terminated by `\n`. Callers keep one writer per stream.
pub fn write_jsonl(path: &Path, records: &[EventRecord]) -> io::Result<()> {
    let mut file = File::create(path)?;
    for rec in records {
        file.write_all(rec.line.as_bytes())?;
        file.write_all(b"\n")?;
    }
    file.flush()
}

// ------------------------------------------------------------------ validation

pub const REQUIRED: [&str; 18] = [
    "schema",
    "producer",
    "run_id",
    "session_id",
    "turn_id",
    "task_id",
    "attempt_id",
    "revision",
    "capture_epoch",
    "display_epoch",
    "seq",
    "event",
    "clock_id",
    "t_ns",
    "error_ns",
    "level",
    "source",
    "result",
];

pub const PRODUCERS: [&str; 6] = ["A", "B", "C", "D", "E", "F"];
pub const LEVELS: [&str; 4] = ["L1", "L2", "L3", "L4"];
pub const SOURCES: [&str; 6] = ["physical", "synthetic", "replay", "process", "model", "oracle"];
pub const RESULTS: [&str; 5] = ["ok", "blocked", "failed", "timeout", "unknown"];

/// Optional keys that may never appear in a C event: they would carry raw
/// coordinates, key identity/content, clipboard, window/control content or
/// identity.
pub const FORBIDDEN_KEYS: [&str; 30] = [
    "point_px",
    "point",
    "px",
    "x",
    "y",
    "pixels",
    "vk",
    "key",
    "keycode",
    "char",
    "chars",
    "text",
    "clipboard",
    "window",
    "window_title",
    "title",
    "control",
    "hwnd",
    "username",
    "user",
    "token",
    "secret",
    "nonce",
    "password",
    "path",
    "pcm",
    "transcript",
    "device_id",
    "deviceid",
    "monitor_rect",
];

const FORBIDDEN_VALUE_FRAGMENTS: [&str; 12] = [
    "\\Users\\",
    "/home/",
    "/Users/",
    "C:\\",
    "c:\\",
    "D:\\",
    "d:\\",
    "\\\\?\\",
    "AppData",
    "/mnt/",
    "wasapi:",
    "{0.0.0.00000000}.",
];

/// Mainline-only decision events that producer C must never forge. Other
/// producers own them; a C stream containing them is rejected.
pub const MAINLINE_ONLY_EVENTS: [&str; 12] = [
    "local.blocked",
    "gateway.blocked",
    "resume.checked",
    "driver.begin",
    "preview.presented",
    "revision.accepted",
    "speech.end",
    "audio.onset",
    "transcript.final",
    "external.effect",
    "verify.end",
    "resource.sample",
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ValidatedEvent {
    pub seq: u64,
    pub producer: String,
    pub run_id: String,
    pub event: String,
    pub source: String,
    pub result: String,
    pub level: String,
}

/// Validate one P4.1 JSONL line for producer C (or generic schema rules for
/// other producers). Returns the parsed metadata or a reason the line must be
/// rejected.
pub fn validate_line(line: &str) -> Result<ValidatedEvent, String> {
    if line.contains('\n') || line.contains('\r') {
        return Err("line contains a line break".into());
    }
    let value = Json::parse(line)?;
    let Json::Obj(_) = &value else {
        return Err("line is not a JSON object".into());
    };
    for key in REQUIRED {
        if value.get(key).is_none() {
            return Err(format!("missing required field '{key}'"));
        }
    }
    for (k, v) in value.pairs() {
        if FORBIDDEN_KEYS.contains(&k.as_str()) {
            return Err(format!("forbidden content-bearing field '{k}'"));
        }
        check_value(&k.clone(), v)?;
    }
    let str_field = |name: &str| -> Result<String, String> {
        value
            .get(name)
            .and_then(|v| v.as_str())
            .map(|s| s.to_string())
            .ok_or_else(|| format!("field '{name}' must be a string"))
    };
    let opt_str_field = |name: &str| -> Result<Option<String>, String> {
        match value.get(name) {
            Some(Json::Null) => Ok(None),
            Some(Json::Str(s)) if !s.is_empty() => Ok(Some(s.clone())),
            _ => Err(format!("field '{name}' must be a non-empty string or null")),
        }
    };
    let int_field = |name: &str, min: i64| -> Result<i64, String> {
        match value.get(name).and_then(|v| v.as_i64()) {
            Some(n) if n >= min => Ok(n),
            _ => Err(format!("field '{name}' must be an integer >= {min}")),
        }
    };
    let schema = str_field("schema")?;
    if schema != SCHEMA {
        return Err(format!("schema must be '{SCHEMA}'"));
    }
    let producer = str_field("producer")?;
    if !PRODUCERS.contains(&producer.as_str()) {
        return Err(format!("producer '{producer}' not in {PRODUCERS:?}"));
    }
    let run_id = str_field("run_id")?;
    if run_id.is_empty() {
        return Err("run_id must not be empty".into());
    }
    for name in ["session_id", "turn_id", "task_id", "attempt_id"] {
        opt_str_field(name)?;
    }
    let revision = int_field("revision", 0)?;
    let _ = revision;
    match value.get("capture_epoch") {
        Some(Json::Null) => {}
        Some(Json::Int(n)) if *n >= 0 => {}
        _ => return Err("field 'capture_epoch' must be a non-negative integer or null".into()),
    }
    match value.get("display_epoch") {
        Some(Json::Null) => {}
        Some(Json::Int(n)) if *n >= 0 => {}
        _ => return Err("field 'display_epoch' must be a non-negative integer or null".into()),
    }
    let seq = int_field("seq", 1)? as u64;
    let event = str_field("event")?;
    if event.is_empty() {
        return Err("event must not be empty".into());
    }
    if producer == PRODUCER {
        if MAINLINE_ONLY_EVENTS.contains(&event.as_str()) {
            return Err(format!("mainline-only event '{event}' must not be produced by C"));
        }
        if !EVENTS.contains(&event.as_str()) {
            return Err(format!("event '{event}' not in {EVENTS:?}"));
        }
    }
    let clock_id = str_field("clock_id")?;
    if clock_id.is_empty() {
        return Err("clock_id must not be empty".into());
    }
    let t_ns = int_field("t_ns", 0)?;
    let _ = t_ns;
    match value.get("error_ns") {
        Some(Json::Null) => {}
        Some(Json::Int(n)) if *n >= 0 => {}
        _ => return Err("field 'error_ns' must be a non-negative integer or null".into()),
    }
    let level = str_field("level")?;
    if !LEVELS.contains(&level.as_str()) {
        return Err(format!("level '{level}' not in {LEVELS:?}"));
    }
    let source = str_field("source")?;
    if !SOURCES.contains(&source.as_str()) {
        return Err(format!("source '{source}' not in {SOURCES:?}"));
    }
    let result = str_field("result")?;
    if !RESULTS.contains(&result.as_str()) {
        return Err(format!("result '{result}' not in {RESULTS:?}"));
    }
    if producer == PRODUCER && event == "input.physical" && result != "ok" {
        return Err(format!("input.physical must have result 'ok', got '{result}'"));
    }
    Ok(ValidatedEvent {
        seq,
        producer,
        run_id,
        event,
        source,
        result,
        level,
    })
}

fn check_value(key: &str, value: &Json) -> Result<(), String> {
    match value {
        Json::Str(s) => {
            let lower = s.to_ascii_lowercase();
            for frag in FORBIDDEN_VALUE_FRAGMENTS {
                if s.contains(frag) || lower.contains(&frag.to_lowercase()) {
                    return Err(format!("field '{key}' contains a private path/identity fragment"));
                }
            }
            Ok(())
        }
        Json::Arr(items) => {
            for v in items {
                check_value(key, v)?;
            }
            Ok(())
        }
        Json::Obj(pairs) => {
            for (k, v) in pairs {
                check_value(k, v)?;
            }
            Ok(())
        }
        _ => Ok(()),
    }
}

/// Validate a whole single-producer stream: every line valid, seq contiguous
/// from 1, one run id and producer per file.
pub fn validate_stream(text: &str) -> Result<Vec<ValidatedEvent>, String> {
    let mut events = Vec::new();
    let mut expected = 1u64;
    let mut run: Option<String> = None;
    let mut producer: Option<String> = None;
    for (idx, line) in text.lines().enumerate() {
        if line.trim().is_empty() {
            if idx == text.lines().count().saturating_sub(1) {
                continue;
            }
            return Err(format!("line {}: empty line", idx + 1));
        }
        let ev = validate_line(line).map_err(|e| format!("line {}: {e}", idx + 1))?;
        if ev.seq != expected {
            return Err(format!(
                "line {}: seq {} does not follow expected {}",
                idx + 1,
                ev.seq,
                expected
            ));
        }
        expected += 1;
        match &run {
            Some(r) if *r != ev.run_id => {
                return Err(format!("line {}: run_id changed within one file", idx + 1));
            }
            None => run = Some(ev.run_id.clone()),
            _ => {}
        }
        match &producer {
            Some(p) if *p != ev.producer => {
                return Err(format!("line {}: producer changed within one file", idx + 1));
            }
            None => producer = Some(ev.producer.clone()),
            _ => {}
        }
        events.push(ev);
    }
    if events.is_empty() {
        return Err("empty stream".into());
    }
    Ok(events)
}