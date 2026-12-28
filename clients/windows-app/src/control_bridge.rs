//! The Aivela control bridge (V1.2-R1, contract sections 3 and 7).
//!
//! The bridge talks to Aivela's loopback task-control entry using the
//! per-runtime endpoint and token the brain publishes on the owner-only
//! WebSocket (`runtime.ready`). It never reads a port or token from the
//! environment and never runs a command, approves a confirmation or touches
//! the desktop: it forwards UI control intents, follows `status`/`watch` and
//! publishes tasks, capabilities and follow annotations to the session worker.
//!
//! Two threads share one [`Shared`] slot:
//!
//! - the control worker blocks on the `ControlRequest` receiver and handles
//!   each request on its own short connection, so a pause/resume/cancel is
//!   never queued behind the status poll or a slow read;
//! - the status poller owns endpoint/generation updates from the session
//!   worker and polls `status` + incremental `watch` at 250 ms while a task
//!   runs and 500 ms when idle. A failed poll withdraws the task and disables
//!   every capability instead of showing a stale task; a new generation
//!   replaces the old one and old answers are dropped.

use std::io::{BufRead, BufReader, Write};
use std::net::TcpStream;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use crate::session::{Capabilities, ControlRequest, ExternalTask, TaskOp, TaskStep, UiCommand};

/// Poll interval while a task runs, and while none does.
const ACTIVE_INTERVAL: Duration = Duration::from_millis(250);
const IDLE_INTERVAL: Duration = Duration::from_millis(500);
/// One control call's budget: loopback and fast.
const CONTROL_TIMEOUT: Duration = Duration::from_secs(3);
/// One status/watch poll's budget.
const POLL_TIMEOUT: Duration = Duration::from_secs(2);
/// V3: how many recent unified events are kept for the UI snapshot.
pub const EVENT_LIST_MAX: usize = 60;
/// Per-event text bounds (payloads are untrusted data, never rendered as HTML).
const EVENT_TEXT_MAX: usize = 160;
const EVENT_ID_MAX: usize = 128;
const EVENT_PAYLOAD_KEYS_MAX: usize = 16;
const EVENT_PAYLOAD_DEPTH_MAX: usize = 3;
const EVENT_PAYLOAD_CHARS_MAX: usize = 1200;

/// A loopback task-control endpoint for exactly one runtime generation.
/// `Debug` redacts the token so it cannot leak into logs.
#[derive(Clone, PartialEq)]
pub struct Endpoint {
    pub host: String,
    pub port: u16,
    pub token: String,
    pub origin: String,
    pub generation: u64,
}

impl std::fmt::Debug for Endpoint {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Endpoint")
            .field("host", &self.host)
            .field("port", &self.port)
            .field("token", &"<redacted>")
            .field("origin", &self.origin)
            .field("generation", &self.generation)
            .finish()
    }
}

/// Whether a payload key names a secret or a raw local path/machine detail
/// that must never reach the UI snapshot.
fn event_secret_key(key: &str) -> bool {
    let l = key.trim().to_ascii_lowercase();
    if l.is_empty() {
        return true;
    }
    matches!(
        l.as_str(),
        "key"
            | "keys"
            | "token"
            | "tokens"
            | "secret"
            | "secrets"
            | "password"
            | "passwd"
            | "pwd"
            | "authorization"
            | "auth"
            | "cookie"
            | "cookies"
            | "credential"
            | "credentials"
            | "bearer"
            | "path"
            | "paths"
            | "file"
            | "files"
            | "filename"
            | "filepath"
            | "cwd"
            | "dir"
            | "directory"
            | "argv"
            | "cmdline"
            | "command"
            | "raw_path"
    ) || l.contains("token")
        || l.contains("secret")
        || l.contains("password")
        || l.contains("passwd")
        || l.contains("api_key")
        || l.contains("apikey")
        || l.contains("credential")
        || l.contains("authorization")
        || l.contains("cookie")
        || l.contains("private_key")
        || l.ends_with("_path")
        || l.ends_with("_dir")
        || l.ends_with("_file")
}

/// Conservative text check: credentials, bearer tokens and absolute local
/// paths are replaced with a marker instead of being shown.
fn sensitive_text(raw: &str) -> bool {
    let l = raw.to_ascii_lowercase();
    if l.starts_with("sk-")
        || l.contains("bearer ")
        || l.contains("api_key=")
        || l.contains("apikey=")
        || l.contains("token=")
        || l.contains("secret=")
        || l.contains("password=")
        || l.contains("authorization:")
    {
        return true;
    }
    if raw.contains('\\') {
        return true;
    }
    let bytes = raw.as_bytes();
    if bytes.len() >= 3 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':' && (bytes[2] == b'/' || bytes[2] == b'\\')
    {
        return true;
    }
    if raw.starts_with('/') && raw.len() > 1 {
        return true;
    }
    if l.contains("/users/") || l.contains("/home/") || l.contains("/tmp/") || l.contains("file://") {
        return true;
    }
    false
}

pub(crate) fn sanitize_event_text(raw: &str, max: usize) -> String {
    if sensitive_text(raw) {
        return "[redacted]".into();
    }
    raw.chars().filter(|c| !c.is_control()).take(max).collect()
}

fn safe_payload_key(key: &str) -> Option<String> {
    if event_secret_key(key) {
        return None;
    }
    let cleaned: String = key
        .trim()
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '-' | '.'))
        .take(40)
        .collect();
    (!cleaned.is_empty()).then_some(cleaned)
}

fn sanitize_payload_value(value: &Value, depth: usize) -> Value {
    if depth > EVENT_PAYLOAD_DEPTH_MAX {
        return Value::Null;
    }
    match value {
        Value::Null | Value::Bool(_) => value.clone(),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                json!(i)
            } else if let Some(u) = n.as_u64() {
                json!(u)
            } else {
                n.as_f64()
                    .filter(|f| f.is_finite())
                    .map(Value::from)
                    .unwrap_or(Value::Null)
            }
        }
        Value::String(s) => Value::String(sanitize_event_text(s, EVENT_TEXT_MAX)),
        Value::Array(items) => Value::Array(
            items
                .iter()
                .take(EVENT_PAYLOAD_KEYS_MAX)
                .map(|v| sanitize_payload_value(v, depth + 1))
                .collect(),
        ),
        Value::Object(map) => {
            let mut out = serde_json::Map::new();
            for (k, v) in map.iter().take(EVENT_PAYLOAD_KEYS_MAX) {
                let Some(key) = safe_payload_key(k) else { continue };
                out.insert(key, sanitize_payload_value(v, depth + 1));
            }
            Value::Object(out)
        }
    }
}

fn sanitize_payload(value: &Value) -> Value {
    if !value.is_object() {
        return json!({});
    }
    let clean = sanitize_payload_value(value, 0);
    if clean.to_string().chars().count() > EVENT_PAYLOAD_CHARS_MAX {
        json!({"truncated": true})
    } else {
        clean
    }
}

fn optional_event_id(value: Option<&Value>) -> Result<Value, String> {
    match value {
        None | Some(Value::Null) => Ok(Value::Null),
        Some(Value::String(s)) => {
            let cleaned = sanitize_event_text(s, EVENT_ID_MAX);
            Ok(if cleaned.is_empty() {
                Value::Null
            } else {
                Value::String(cleaned)
            })
        }
        Some(_) => Err("bad event identity".into()),
    }
}

/// Validate and sanitize one EventStream envelope into the UI-facing shape.
/// Only the documented, bounded fields survive; anything malformed is an
/// error so the caller can fail closed instead of showing partial data.
fn sanitize_event(value: &Value) -> Result<Value, String> {
    let obj = value.as_object().ok_or("event is not an object")?;
    if obj.get("schema_version").and_then(Value::as_u64) != Some(1) {
        return Err("event schema_version is not 1".into());
    }
    let seq = obj
        .get("seq")
        .and_then(Value::as_u64)
        .filter(|s| *s > 0)
        .ok_or("event seq is not a positive integer")?;
    let kind = obj.get("kind").and_then(Value::as_str).ok_or("event kind is missing")?;
    if kind.is_empty()
        || kind.len() > 80
        || !kind
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-'))
    {
        return Err("event kind is malformed".into());
    }
    let task_id = optional_event_id(obj.get("task_id"))?;
    let revision = match obj.get("revision") {
        None | Some(Value::Null) => Value::Null,
        Some(v) => Value::Number(v.as_u64().ok_or("event revision is not an unsigned integer")?.into()),
    };
    let attempt_id = optional_event_id(obj.get("attempt_id"))?;
    if matches!(kind, "action.started" | "action.result") && attempt_id.is_null() {
        return Err("execution event without attempt_id".into());
    }
    let payload = match obj.get("payload") {
        None | Some(Value::Null) => json!({}),
        Some(v) if v.is_object() => sanitize_payload(v),
        Some(_) => return Err("event payload is not an object".into()),
    };
    Ok(json!({
        "schema_version": 1,
        "seq": seq,
        "kind": kind,
        "task_id": task_id,
        "revision": revision,
        "attempt_id": attempt_id,
        "payload": payload,
    }))
}

fn parse_snapshot(value: &Value) -> Result<(u64, Vec<Value>), String> {
    let obj = value.as_object().ok_or("events_snapshot: not an object")?;
    if obj.get("schema_version").and_then(Value::as_u64) != Some(1) {
        return Err("events_snapshot: bad schema_version".into());
    }
    let seq = obj
        .get("seq")
        .and_then(Value::as_u64)
        .ok_or("events_snapshot: bad seq")?;
    let first_seq = obj
        .get("first_seq")
        .and_then(Value::as_u64)
        .ok_or("events_snapshot: bad first_seq")?;
    if first_seq > seq {
        return Err("events_snapshot: first_seq beyond seq".into());
    }
    let arr = obj
        .get("events")
        .and_then(Value::as_array)
        .ok_or("events_snapshot: bad events")?;
    let mut sanitized = Vec::with_capacity(arr.len());
    let mut prev = 0u64;
    for ev in arr {
        let clean = sanitize_event(ev)?;
        let ev_seq = clean
            .get("seq")
            .and_then(Value::as_u64)
            .ok_or("events_snapshot: bad event seq")?;
        if ev_seq > seq {
            return Err("events_snapshot: event beyond stream seq".into());
        }
        if prev == 0 {
            if ev_seq < first_seq {
                return Err("events_snapshot: event older than first_seq".into());
            }
        } else if ev_seq != prev.saturating_add(1) {
            return Err("events_snapshot: out-of-order events".into());
        }
        prev = ev_seq;
        sanitized.push(clean);
    }
    if sanitized.len() > EVENT_LIST_MAX {
        let drain = sanitized.len() - EVENT_LIST_MAX;
        sanitized.drain(..drain);
    }
    Ok((seq, sanitized))
}

/// The bridge's cursor over the unified EventStream. It is pure: responses
/// are validated before any local state changes, so malformed or stale data
/// can never leave stale events on screen.
#[derive(Default)]
struct EventStreamClient {
    events: Vec<Value>,
    seq: u64,
    resync_count: u64,
    ready: bool,
}

impl EventStreamClient {
    fn reset(&mut self) {
        *self = EventStreamClient::default();
    }

    /// Drop the visible events and require a fresh snapshot next poll.
    fn clear(&mut self) {
        self.events.clear();
        self.seq = 0;
        self.ready = false;
    }

    fn apply_snapshot(&mut self, value: &Value) -> Result<(), String> {
        let (seq, events) = parse_snapshot(value)?;
        self.events = events;
        self.seq = seq;
        self.ready = true;
        Ok(())
    }

    /// Apply one `events_since` answer. Returns true when the stream asked
    /// for a resync and the local list was replaced from its snapshot.
    fn apply_delta(&mut self, value: &Value) -> Result<bool, String> {
        let obj = value.as_object().ok_or("events_since: not an object")?;
        if obj.get("schema_version").and_then(Value::as_u64) != Some(1) {
            return Err("events_since: bad schema_version".into());
        }
        if let Some(from) = obj.get("from_seq") {
            let from = from.as_u64().ok_or("events_since: bad from_seq")?;
            if from != self.seq {
                return Err("events_since: from_seq does not match the cursor".into());
            }
        }
        let resync = obj
            .get("resync_required")
            .and_then(Value::as_bool)
            .ok_or("events_since: bad resync_required")?;
        if resync {
            let snap = obj.get("snapshot").ok_or("events_since: resync without snapshot")?;
            let (seq, events) = parse_snapshot(snap)?;
            self.events = events;
            self.seq = seq;
            self.resync_count = self.resync_count.saturating_add(1);
            self.ready = true;
            return Ok(true);
        }
        let resp_seq = obj.get("seq").and_then(Value::as_u64).ok_or("events_since: bad seq")?;
        if resp_seq < self.seq {
            return Err("events_since: stale stream seq".into());
        }
        let arr = obj
            .get("events")
            .and_then(Value::as_array)
            .ok_or("events_since: bad events")?;
        if arr.is_empty() {
            if resp_seq != self.seq {
                return Err("events_since: newer seq without events".into());
            }
            return Ok(false);
        }
        let mut prev = self.seq;
        let mut clean_events = Vec::with_capacity(arr.len());
        for ev in arr {
            let clean = sanitize_event(ev)?;
            let ev_seq = clean
                .get("seq")
                .and_then(Value::as_u64)
                .ok_or("events_since: bad event seq")?;
            if ev_seq != prev.saturating_add(1) {
                return Err("events_since: out-of-order event seq".into());
            }
            prev = ev_seq;
            clean_events.push(clean);
        }
        if prev > resp_seq {
            return Err("events_since: event newer than stream seq".into());
        }
        self.seq = prev;
        self.events.extend(clean_events);
        if self.events.len() > EVENT_LIST_MAX {
            let drain = self.events.len() - EVENT_LIST_MAX;
            self.events.drain(..drain);
        }
        Ok(false)
    }
}

fn push_events(session_tx: &Sender<UiCommand>, client: &EventStreamClient) {
    let _ = session_tx.send(UiCommand::PublishEvents {
        events: client.events.clone(),
        seq: client.seq,
        resync_count: client.resync_count,
    });
}

/// Session worker -> bridge: a validated runtime endpoint became ready, or
/// the runtime stopped (optionally naming the generation that stopped).
#[derive(Clone, Debug)]
pub enum BridgeUpdate {
    Ready(Endpoint),
    Stopped { generation: Option<u64> },
}

#[derive(Default)]
struct Shared {
    endpoint: Option<Endpoint>,
    task_phase: String,
}

/// Where the bridge's readings are kept between polls.
pub struct Bridge {
    stop: Arc<AtomicBool>,
    /// The last call error, for diagnostics in the Manager's log.
    last_error: Arc<Mutex<Option<String>>>,
}

static REQUEST_SEQ: AtomicU64 = AtomicU64::new(1);

fn next_request_id() -> String {
    let n = REQUEST_SEQ.fetch_add(1, Ordering::Relaxed);
    format!("req-{}-{n}", std::process::id())
}

/// One authenticated call on a fresh short connection: one JSON line in, one
/// JSON object out. The token only travels on loopback, never in a log line.
fn call(ep: &Endpoint, op: &str, mut fields: Value, timeout: Duration) -> Result<Value, String> {
    let mut body = json!({
        "op": op,
        "origin": ep.origin,
        "token": ep.token,
        "request_id": next_request_id(),
    });
    if let (Some(dst), Some(src)) = (body.as_object_mut(), fields.as_object_mut()) {
        for (k, v) in src {
            dst.insert(k.clone(), v.clone());
        }
    }
    let stream = TcpStream::connect((ep.host.as_str(), ep.port)).map_err(|e| format!("{op}: connect: {e}"))?;
    stream
        .set_read_timeout(Some(timeout))
        .and_then(|_| stream.set_write_timeout(Some(timeout)))
        .map_err(|e| format!("{op}: timeout: {e}"))?;
    {
        let mut w = &stream;
        let mut line = serde_json::to_vec(&body).map_err(|e| format!("{op}: encode: {e}"))?;
        line.push(b'\n');
        w.write_all(&line).map_err(|e| format!("{op}: write: {e}"))?;
        w.flush().map_err(|e| format!("{op}: flush: {e}"))?;
    }
    let mut reader = BufReader::new(stream);
    let mut answer = String::new();
    reader.read_line(&mut answer).map_err(|e| format!("{op}: read: {e}"))?;
    if answer.trim().is_empty() {
        return Err(format!("{op}: the entry closed without an answer"));
    }
    let value: Value = serde_json::from_str(answer.trim()).map_err(|e| format!("{op}: decode: {e}"))?;
    if value.get("ok").and_then(Value::as_bool) == Some(true) {
        Ok(value.get("value").cloned().unwrap_or(Value::Null))
    } else {
        // Bounded server-side error text; never the request or token.
        let message = value.get("error").and_then(Value::as_str).unwrap_or("refused");
        Err(format!("{op}: {}", message.chars().take(200).collect::<String>()))
    }
}

/// The published task from a `status` value, if the entry has one.
fn step_of(value: &Value) -> Option<TaskStep> {
    Some(TaskStep {
        action_id: value.get("action_id")?.as_str()?.to_string(),
        operation: value.get("operation").and_then(Value::as_str).unwrap_or("").to_string(),
        status: value
            .get("status")
            .and_then(Value::as_str)
            .unwrap_or("unknown")
            .to_string(),
        revision: value.get("revision").and_then(Value::as_u64).unwrap_or(0),
        evidence: value.get("evidence").cloned(),
        updated_at: value.get("updated_at").and_then(Value::as_f64).unwrap_or(0.0),
    })
}

pub(crate) fn task_of(status: &Value) -> Option<ExternalTask> {
    let task = status.get("task")?.as_object()?;
    let steps = status
        .get("steps")
        .and_then(Value::as_array)
        .map(|rows| rows.iter().filter_map(step_of).collect())
        .unwrap_or_default();
    Some(ExternalTask {
        id: task.get("id")?.as_str()?.to_string(),
        revision: task.get("revision").and_then(Value::as_u64).unwrap_or(0),
        phase: task
            .get("phase")
            .and_then(Value::as_str)
            .unwrap_or("unknown")
            .to_string(),
        title: task.get("title").and_then(Value::as_str).unwrap_or("").to_string(),
        verified_count: task.get("verified_count").and_then(Value::as_u64),
        total: task.get("total").and_then(Value::as_u64),
        app: task.get("app").and_then(Value::as_str).map(str::to_string),
        mode: task.get("mode").and_then(Value::as_str).map(str::to_string),
        started_at: task.get("started_at").and_then(Value::as_f64),
        updated_at: task.get("updated_at").and_then(Value::as_f64),
        finished_at: task.get("finished_at").and_then(Value::as_f64),
        last_error: task.get("last_error").and_then(Value::as_str).unwrap_or("").to_string(),
        result_summary: task
            .get("result_summary")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string(),
        steps,
    })
}

/// The capabilities the entry reports, or all false.
fn caps_of(status: &Value) -> Capabilities {
    let caps = status.get("capabilities");
    let flag = |k: &str| caps.and_then(|c| c.get(k)).and_then(Value::as_bool).unwrap_or(false);
    Capabilities {
        pause: flag("pause"),
        resume: flag("resume"),
        revise: flag("revise"),
        cancel: flag("cancel"),
        target_tracking: flag("target_tracking"),
    }
}

fn terminal(phase: &str) -> bool {
    matches!(
        phase,
        "done" | "completed" | "failed" | "cancelled" | "canceled" | "stopped" | "aborted"
    )
}

/// A table-space rectangle from status/follow as `[x, y, w, h]`, only when
/// it is a valid positive rectangle. Mapping happens in the session worker
/// with the real frame mapping; nothing is guessed here.
fn rect_of(value: Option<&Value>) -> Option<[f64; 4]> {
    let arr = value?.as_array()?;
    if arr.len() != 4 {
        return None;
    }
    let mut out = [0.0; 4];
    for (i, v) in arr.iter().enumerate() {
        let n = v.as_f64()?;
        if !n.is_finite() {
            return None;
        }
        out[i] = n;
    }
    (out[2] > 0.0 && out[3] > 0.0).then_some(out)
}

/// The follow annotation command for the current task's status target, if
/// the entry reports a valid authorized target.
fn target_annotation(status: &Value) -> Option<Value> {
    let target = status.get("target")?;
    if target.get("valid").and_then(Value::as_bool) != Some(true) {
        return None;
    }
    let rect = rect_of(target.get("rect"))?;
    let task = status.get("task")?.as_object()?;
    let task_id = task.get("id")?.as_str()?;
    let window = target.get("window").and_then(Value::as_str).unwrap_or("");
    // Reuse the follow subscription's own annotation id when the backend
    // supplies one, so the status target and the watch follow event update
    // the same overlay entry instead of drawing two overlapping outlines.
    let annotation_id = target
        .get("annotation_id")
        .and_then(Value::as_str)
        .filter(|id| !id.is_empty())
        .map(str::to_string)
        .unwrap_or_else(|| format!("target-{task_id}"));
    let label = target
        .get("label")
        .and_then(Value::as_str)
        .filter(|label| !label.is_empty() && !label.starts_with("target_app:"))
        .unwrap_or("");
    Some(json!({
        "annotation_id": annotation_id,
        "task_id": task_id,
        "rect": rect,
        "label": label,
        "window": window,
        "desktop_revision": status.get("desktop").and_then(|d| d.get("revision")).and_then(Value::as_u64).unwrap_or(0),
    }))
}

fn target_rect_of(pres: &Value) -> Option<Value> {
    let target = pres.get("target")?;
    if target.get("visible").and_then(Value::as_bool) != Some(true) {
        return None;
    }
    let rect = target.get("rect")?.as_object()?;
    let x = rect.get("x")?.as_i64()?;
    let y = rect.get("y")?.as_i64()?;
    let w = rect.get("w")?.as_i64()?;
    let h = rect.get("h")?.as_i64()?;
    if w <= 0 || h <= 0 {
        return None;
    }
    Some(json!({"x": x, "y": y, "w": w, "h": h}))
}

/// Translate one trusted presentation event (from the structured runtime's
/// `watch` stream) into the overlay command the UI understands. Action
/// feedback is automatic: the model never draws these itself. Invisible
/// targets produce no overlay geometry (the task pill still shows status).
pub fn presentation_overlay_command(kind: &str, pres: &Value) -> Option<Value> {
    let seq = pres.get("seq").and_then(Value::as_u64).unwrap_or(0);
    let generation = pres.get("session_generation").and_then(Value::as_u64).unwrap_or(0);
    let label = pres
        .get("presentation")
        .and_then(|p| p.get("label"))
        .and_then(Value::as_str)
        .unwrap_or("");
    let ttl = pres
        .get("presentation")
        .and_then(|p| p.get("ttl_ms"))
        .and_then(Value::as_u64)
        .unwrap_or(900)
        .clamp(100, 8000);
    match kind {
        "action.started" | "action.result" => {
            let action_id = pres
                .get("action_id")
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())?;
            let id = format!("action-{action_id}");
            if kind == "action.result" {
                let outcome = pres.get("outcome").and_then(Value::as_str).unwrap_or("");
                if outcome == "verified" {
                    let rect = target_rect_of(pres)?;
                    return Some(json!({
                        "op": "upsert", "annotation_id": id, "rect": rect,
                        "label": label, "style": "success", "kind": "outline",
                        "ttl_ms": ttl.min(1200), "generation": generation, "seq": seq,
                        "category": "action"
                    }));
                }
                let style = if outcome == "failed" { "danger" } else { "warning" };
                let Some(rect) = target_rect_of(pres) else {
                    return Some(json!({"op": "remove", "annotation_id": id, "category": "action"}));
                };
                return Some(json!({
                    "op": "upsert", "annotation_id": id, "rect": rect,
                    "label": label, "style": style, "kind": "outline",
                    "ttl_ms": ttl.max(1200), "generation": generation, "seq": seq,
                    "category": "action"
                }));
            }
            let rect = target_rect_of(pres)?;
            Some(json!({
                "op": "upsert", "annotation_id": id, "rect": rect,
                "label": label, "style": "accent", "kind": "pointer",
                "ttl_ms": ttl, "generation": generation, "seq": seq,
                "category": "action"
            }))
        }
        "annotation.upsert" => {
            let ann = pres.get("annotation")?;
            let id = ann.get("annotation_id").and_then(Value::as_str)?;
            let rect = ann.get("rect")?.clone();
            Some(json!({
                "op": "upsert", "annotation_id": id, "rect": rect,
                "label": ann.get("label").cloned().unwrap_or(Value::Null),
                "style": ann.get("style").cloned().unwrap_or(json!("accent")),
                "kind": ann.get("kind").cloned().unwrap_or(json!("outline")),
                "ttl_ms": ann.get("ttl_ms").cloned().unwrap_or(json!(4000)),
                "generation": ann.get("generation").cloned().unwrap_or(Value::from(generation)),
                "seq": ann.get("seq").cloned().unwrap_or(Value::from(seq)),
                "category": "annotation"
            }))
        }
        "annotation.remove" => {
            let id = pres.get("annotation_id").and_then(Value::as_str)?;
            Some(json!({"op": "remove", "annotation_id": id, "category": "annotation"}))
        }
        "annotation.clear" | "scope.reset" => Some(json!({
            "op": "clear",
            "generation": pres.get("scope_generation").and_then(Value::as_u64).unwrap_or(generation),
            "seq": seq,
            "category": "system"
        })),
        _ => None,
    }
}

impl Bridge {
    /// Start the bridge worker and poller. The worker owns the receiver of
    /// forwarded task controls; the poller waits for `runtime.ready` updates
    /// from the session worker. Nothing is polled until an endpoint arrives.
    pub fn start(
        session_tx: Sender<UiCommand>,
        control_rx: Receiver<ControlRequest>,
        runtime_rx: Receiver<BridgeUpdate>,
    ) -> Result<Bridge, String> {
        let stop = Arc::new(AtomicBool::new(false));
        let last_error = Arc::new(Mutex::new(None));
        let shared = Arc::new(Mutex::new(Shared::default()));

        // Control worker: dedicated, short blocking waits, never behind the
        // status poll.
        {
            let stop = Arc::clone(&stop);
            let shared = Arc::clone(&shared);
            let session_tx = session_tx.clone();
            let last_error = Arc::clone(&last_error);
            std::thread::Builder::new()
                .name("aivela-bridge-control".into())
                .spawn(move || {
                    while !stop.load(Ordering::Relaxed) {
                        let req = match control_rx.recv_timeout(Duration::from_millis(25)) {
                            Ok(req) => req,
                            Err(RecvTimeoutError::Timeout) => continue,
                            Err(RecvTimeoutError::Disconnected) => break,
                        };
                        let (ep, phase) = {
                            let guard = shared.lock().ok();
                            let ep = guard.as_ref().and_then(|g| g.endpoint.clone());
                            let phase = guard
                                .as_ref()
                                .map(|g| g.task_phase.clone())
                                .filter(|p| !p.is_empty())
                                .unwrap_or_else(|| "unknown".into());
                            (ep, phase)
                        };
                        if let Some((epoch, origin, generation, action)) = req.explicit {
                            use crate::collaboration::{field, outcome};
                            let Some(ep) = ep.filter(|x| x.origin == origin && x.generation == generation) else {
                                let _ = session_tx.send(UiCommand::CollabResult(
                                    epoch,
                                    outcome(&action, "rejected", "Session changed"),
                                ));
                                continue;
                            };
                            // Never serialize UI input into the authenticated envelope wholesale.
                            // A slow update must not block a subsequent cancellation.
                            let tx = session_tx.clone();
                            let _ = std::thread::Builder::new()
                                .name("aivela-bound-control".into())
                                .spawn(move || {
                                    let mut fields = json!({"command_id":action["command_id"]});
                                    let cmd = field(&action, "cmd");
                                    if cmd.starts_with("queue_") {
                                        if cmd == "queue_remove" {
                                            fields["queue_id"] = action["queue_id"].clone();
                                        }
                                    } else {
                                        fields["task_id"] = action["task_id"].clone();
                                        fields["revision"] = action["revision"].clone();
                                    }
                                    let op = if cmd == "revise" {
                                        fields["instruction"] = action["instruction"].clone();
                                        fields["reason"] = action["instruction"].clone();
                                        fields["constraints"] = json!({});
                                        "update"
                                    } else {
                                        cmd
                                    };
                                    let row = match call(&ep, op, fields, CONTROL_TIMEOUT) {
                                        Ok(value) => {
                                            let mut row = outcome(
                                                &action,
                                                value["outcome"].as_str().unwrap_or("received"),
                                                field(&value, "error"),
                                            );
                                            if value["revision"].is_u64() {
                                                row["revision"] = value["revision"].clone();
                                            }
                                            row
                                        }
                                        Err(e)
                                            if e.contains(": read:")
                                                || e.contains(": write:")
                                                || e.contains(": flush:")
                                                || e.contains("closed without")
                                                || e.contains(": decode:") =>
                                        {
                                            outcome(&action, "unknown", "Delivery unconfirmed")
                                        }
                                        Err(_) => outcome(&action, "rejected", "Control request refused"),
                                    };
                                    let _ = tx.send(UiCommand::CollabResult(epoch, row));
                                });
                            continue;
                        }
                        let kind = req.op.kind().to_string();
                        let Some(ep) = ep else {
                            let _ = session_tx.send(UiCommand::ControlResult {
                                task_id: req.task_id,
                                revision: req.revision,
                                kind,
                                accepted: false,
                                error: Some("runtime not connected".into()),
                                phase,
                            });
                            continue;
                        };
                        let (op, extra) = match &req.op {
                            TaskOp::Pause => ("pause", json!({"task_id": req.task_id, "revision": req.revision})),
                            TaskOp::Resume => ("resume", json!({"task_id": req.task_id, "revision": req.revision})),
                            TaskOp::Cancel => ("cancel", json!({"task_id": req.task_id, "revision": req.revision})),
                            TaskOp::Revise { instruction } => (
                                "update",
                                json!({
                                    "task_id": req.task_id,
                                    "revision": req.revision,
                                    "instruction": instruction,
                                    "reason": instruction,
                                    "constraints": {},
                                }),
                            ),
                        };
                        match call(&ep, op, extra, CONTROL_TIMEOUT) {
                            Ok(value) => {
                                let accepted = value.get("accepted").and_then(Value::as_bool).unwrap_or(true);
                                let phase = value
                                    .get("phase")
                                    .and_then(Value::as_str)
                                    .map(str::to_string)
                                    .unwrap_or_else(|| phase.clone());
                                if let Ok(mut slot) = last_error.lock() {
                                    *slot = None;
                                }
                                let error = if accepted {
                                    None
                                } else {
                                    value
                                        .get("error")
                                        .and_then(Value::as_str)
                                        .map(|e| e.chars().take(200).collect())
                                        .or_else(|| Some("refused".into()))
                                };
                                let _ = session_tx.send(UiCommand::ControlResult {
                                    task_id: req.task_id,
                                    revision: req.revision,
                                    kind,
                                    accepted,
                                    error,
                                    phase,
                                });
                            }
                            Err(e) => {
                                if let Ok(mut slot) = last_error.lock() {
                                    *slot = Some(e.clone());
                                }
                                let _ = session_tx.send(UiCommand::ControlResult {
                                    task_id: req.task_id,
                                    revision: req.revision,
                                    kind,
                                    accepted: false,
                                    error: Some(e.chars().take(200).collect()),
                                    phase,
                                });
                            }
                        }
                    }
                })
                .map_err(|e| format!("bridge control thread: {e}"))?;
        }

        // Status poller / endpoint owner.
        {
            let stop = Arc::clone(&stop);
            let shared = Arc::clone(&shared);
            let session_tx = session_tx.clone();
            let last_error = Arc::clone(&last_error);
            std::thread::Builder::new()
                .name("aivela-bridge-poll".into())
                .spawn(move || {
                    let mut last_collab=None;
                    let mut last_caps: Option<Capabilities> = None;
                    let mut last_task_key: Option<ExternalTask> = None;
                    let mut last_watch_seq: u64 = 0;
                    let mut last_annotation: Option<String> = None;
                    let mut last_pres_generation: u64 = 0;
                    let mut failed = false;
                    let mut active = false;
                    let mut events_client = EventStreamClient::default();
                    let mut next_poll = Instant::now();

                    let publish_failure = |session_tx: &Sender<UiCommand>,
                                           last_annotation: &mut Option<String>,
                                           pres_generation: u64| {
                        if let Some(id) = last_annotation.take() {
                            let _ = session_tx.send(UiCommand::PublishAnnotation {
                                annotation_id: id,
                                update: None,
                            });
                        }
                        // Clear every overlay annotation of the lost runtime
                        // generation (no stale feedback survives a disconnect).
                        let _ = session_tx.send(UiCommand::PublishPresentation(json!({
                            "op": "clear",
                            "generation": pres_generation,
                            "seq": u64::MAX,
                            "category": "system"
                        })));
                    };

                    while !stop.load(Ordering::Relaxed) {
                        let wait = next_poll
                            .saturating_duration_since(Instant::now())
                            .min(Duration::from_millis(50));
                        match runtime_rx.recv_timeout(wait.max(Duration::from_millis(5))) {
                            Ok(BridgeUpdate::Ready(ep)) => {
                                last_collab=None;
                                let accepted = {
                                    let mut g = match shared.lock() {
                                        Ok(g) => g,
                                        Err(_) => break,
                                    };
                                    match &g.endpoint {
                                        Some(old) if old.generation > ep.generation => false,
                                        _ => {
                                            g.endpoint = Some(ep.clone());
                                            g.task_phase.clear();
                                            true
                                        }
                                    }
                                };
                                if accepted {
                                    last_caps = None;
                                    last_task_key = None;
                                    last_watch_seq = 0;
                                    last_pres_generation = 0;
                                    failed = false;
                                    active = false;
                                    // A new runtime generation starts a fresh
                                    // event cursor: the old stream's events
                                    // must not leak into the new one.
                                    events_client.reset();
                                    push_events(&session_tx, &events_client);
                                    next_poll = Instant::now();
                                }
                            }
                            Ok(BridgeUpdate::Stopped { generation }) => {
                                let cleared = {
                                    let mut g = match shared.lock() {
                                        Ok(g) => g,
                                        Err(_) => break,
                                    };
                                    let matches = match (generation, &g.endpoint) {
                                        (None, _) => true,
                                        (Some(gen_id), Some(old)) => gen_id == old.generation,
                                        (Some(_), None) => true,
                                    };
                                    if matches {
                                        g.endpoint = None;
                                        g.task_phase.clear();
                                    }
                                    matches
                                };
                                if cleared {
                                    last_caps = Some(Capabilities::NONE);
                                    last_task_key = None;
                                    last_watch_seq = 0;
                                    active = false;
                                    failed = false;
                                    events_client.reset();
                                    push_events(&session_tx, &events_client);
                                    publish_failure(&session_tx, &mut last_annotation, last_pres_generation);
                                    // The worker already withdrew capabilities and the old task.
                                }
                            }
                            Err(RecvTimeoutError::Timeout) => {}
                            Err(RecvTimeoutError::Disconnected) => break,
                        }

                        let ep = match shared.lock().ok().and_then(|g| g.endpoint.clone()) {
                            Some(ep) => ep,
                            None => {
                                next_poll = Instant::now() + Duration::from_millis(100);
                                continue;
                            }
                        };
                        if Instant::now() < next_poll {
                            continue;
                        }

                        match call(&ep, "status", json!({}), POLL_TIMEOUT) {
                            Ok(status) => {
                                // Drop an answer from a replaced generation.
                                let current = shared.lock().ok().and_then(|g| g.endpoint.clone());
                                if current.as_ref().map(|e| e.generation) != Some(ep.generation) {
                                    next_poll = Instant::now() + Duration::from_millis(10);
                                    continue;
                                }
                                if failed {
                                    failed = false;
                                }
                                if let Ok(mut slot) = last_error.lock() {
                                    *slot = None;
                                }
                                let collab=json!({"capabilities":status["capabilities"],"history":status["history"],"queue":status["queue"],
                                    "queue_paused":status["queue_paused"],
                                    "task_id":status["task"]["id"],"phase":status["task"]["phase"],
                                    "execution_epoch":status["task"]["execution_epoch"],
                                    "writer_in_flight":status["task"]["writer_in_flight"],
                                    "dispatch_blocked":status["task"]["dispatch_blocked"],
                                    "pause_reasons":status.get("pause_reasons").unwrap_or(&status["task"]["pause_reasons"]),"command_receipts":status["command_receipts"]});
                                if last_collab.as_ref()!=Some(&collab){
                                    let _=session_tx.send(UiCommand::CollabStatus(ep.origin.clone(),ep.generation,collab.clone()));
                                    last_collab=Some(collab);
                                }
                                let caps = caps_of(&status);
                                if last_caps != Some(caps) {
                                    let _ = session_tx.send(UiCommand::PublishCapabilities(ep.origin.clone(), ep.generation, caps));
                                    last_caps = Some(caps);
                                }
                                let task = task_of(&status);
                                let key = task.clone();
                                if key != last_task_key {
                                    let _ = session_tx.send(UiCommand::PublishTask(ep.origin.clone(), ep.generation, task.clone()));
                                    last_task_key = key;
                                }
                                if let Ok(mut g) = shared.lock() {
                                    g.task_phase = task.as_ref().map(|t| t.phase.clone()).unwrap_or_default();
                                }
                                active = task.as_ref().is_some_and(|t| !terminal(&t.phase));

                                // Follow target: only while a live task has a
                                // valid authorized target; remove when gone.
                                let ann = if active {
                                    target_annotation(&status)
                                } else {
                                    None
                                };
                                match ann {
                                    Some(a) => {
                                        let id = a
                                            .get("annotation_id")
                                            .and_then(Value::as_str)
                                            .unwrap_or("target")
                                            .to_string();
                                        if let Some(old) = last_annotation.as_deref()
                                            && old != id
                                        {
                                            let _ = session_tx.send(UiCommand::PublishAnnotation {
                                                annotation_id: old.to_string(),
                                                update: None,
                                            });
                                        }
                                        last_annotation = Some(id.clone());
                                        let _ = session_tx.send(UiCommand::PublishAnnotation {
                                            annotation_id: id,
                                            update: Some(a),
                                        });
                                    }
                                    None => {
                                        if let Some(old) = last_annotation.take() {
                                            let _ = session_tx.send(UiCommand::PublishAnnotation {
                                                annotation_id: old,
                                                update: None,
                                            });
                                        }
                                    }
                                }

                                // Incremental watch events (phase + follow).
                                match call(&ep, "watch", json!({"since": last_watch_seq}), POLL_TIMEOUT) {
                                    Ok(watch) => {
                                        let current = shared.lock().ok().and_then(|g| g.endpoint.clone());
                                        if current.as_ref().map(|e| e.generation) == Some(ep.generation) {
                                            let seq = watch.get("seq").and_then(Value::as_u64).unwrap_or(last_watch_seq);
                                            last_watch_seq = last_watch_seq.max(seq);
                                            for ev in watch.get("events").and_then(Value::as_array).into_iter().flatten() {
                                                match ev.get("kind").and_then(Value::as_str) {
                                                    Some("follow") => {
                                                        let Some(id) = ev
                                                            .get("annotation_id")
                                                            .and_then(Value::as_str)
                                                            .filter(|s| !s.is_empty())
                                                        else {
                                                            continue;
                                                        };
                                                        let upsert = ev.get("status").and_then(Value::as_str) == Some("upsert")
                                                            && rect_of(ev.get("rect")).is_some();
                                                        let update = if upsert {
                                                            Some(json!({
                                                                "annotation_id": id,
                                                                "task_id": ev.get("task_id").cloned().unwrap_or(Value::Null),
                                                                "rect": ev.get("rect").cloned().unwrap_or(Value::Null),
                                                                "label": ev.get("label").cloned().unwrap_or(Value::Null),
                                                                "window": ev.get("window").cloned().unwrap_or(Value::Null),
                                                                "desktop_revision": ev.get("desktop_revision").cloned().unwrap_or(Value::Null),
                                                            }))
                                                        } else {
                                                            None
                                                        };
                                                        if update.is_none() && last_annotation.as_deref() == Some(id) {
                                                            last_annotation = None;
                                                        }
                                                        let _ = session_tx.send(UiCommand::PublishAnnotation {
                                                            annotation_id: id.to_string(),
                                                            update,
                                                        });
                                                    }
                                                    Some("clear") => {
                                                        if let Some(old) = last_annotation.take() {
                                                            let _ = session_tx.send(UiCommand::PublishAnnotation {
                                                                annotation_id: old,
                                                                update: None,
                                                            });
                                                        }
                                                    }
                                                    maybe_kind => {
                                                        if let Some(pres) = ev.get("presentation") {
                                                            if let Some(pres_gen) = pres.get("session_generation").and_then(Value::as_u64) {
                                                                last_pres_generation = last_pres_generation.max(pres_gen);
                                                            }
                                                            if let Some(kind) = maybe_kind
                                                                && let Some(cmd) = presentation_overlay_command(kind, pres)
                                                            {
                                                                let _ = session_tx.send(UiCommand::PublishPresentation(cmd));
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                    Err(e) => {
                                        if let Ok(mut slot) = last_error.lock() {
                                            *slot = Some(e);
                                        }
                                    }
                                }

                                // V3 unified EventStream: the first poll after
                                // endpoint ready takes a snapshot; every later
                                // poll advances from the cursor. Malformed or
                                // out-of-order answers clear the visible list
                                // and force a fresh snapshot next poll (fail
                                // closed: no stale events shown).
                                let since = events_client.seq;
                                let snapshot_next = !events_client.ready;
                                let fetched = if snapshot_next {
                                    call(&ep, "events_snapshot", json!({}), POLL_TIMEOUT)
                                } else {
                                    call(&ep, "events_since", json!({"since": since}), POLL_TIMEOUT)
                                };
                                let current = shared.lock().ok().and_then(|g| g.endpoint.clone());
                                if current.as_ref().map(|e| e.generation) == Some(ep.generation) {
                                    let applied = match fetched {
                                        Ok(value) => {
                                            if snapshot_next {
                                                events_client.apply_snapshot(&value)
                                            } else {
                                                events_client.apply_delta(&value).map(|_| ())
                                            }
                                        }
                                        Err(e) => Err(e),
                                    };
                                    match applied {
                                        Ok(()) => push_events(&session_tx, &events_client),
                                        Err(e) => {
                                            if let Ok(mut slot) = last_error.lock() {
                                                *slot = Some(e);
                                            }
                                            events_client.clear();
                                            push_events(&session_tx, &events_client);
                                        }
                                    }
                                }
                            }
                            Err(e) => {
                                if let Ok(mut slot) = last_error.lock() {
                                    *slot = Some(e);
                                }
                                let current = shared.lock().ok().and_then(|g| g.endpoint.clone());
                                if current.as_ref().map(|e| e.generation) == Some(ep.generation) && !failed {
                                    last_collab=None;
                                    let _=session_tx.send(UiCommand::CollabStatus(ep.origin.clone(),ep.generation,json!({})));
                                    let _ = session_tx.send(UiCommand::PublishTask(ep.origin.clone(), ep.generation, None));
                                    let _ = session_tx.send(UiCommand::PublishCapabilities(ep.origin.clone(), ep.generation, Capabilities::NONE));
                                    failed = true;
                                    last_caps = Some(Capabilities::NONE);
                                    last_task_key = None;
                                    active = false;
                                    events_client.clear();
                                    push_events(&session_tx, &events_client);
                                    publish_failure(&session_tx, &mut last_annotation, last_pres_generation);
                                }
                            }
                        }
                        next_poll = Instant::now() + if active { ACTIVE_INTERVAL } else { IDLE_INTERVAL };
                    }
                })
                .map_err(|e| format!("bridge poll thread: {e}"))?;
        }

        Ok(Bridge { stop, last_error })
    }

    /// Ask the bridge to stop. Called on quit, after the worker is shut down.
    pub fn stop(&self) {
        self.stop.store(true, Ordering::Relaxed);
    }

    /// The last call error, for the Manager's log line.
    pub fn last_error(&self) -> Option<String> {
        self.last_error.lock().ok().and_then(|g| g.clone())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn endpoint_debug_redacts_the_token() {
        let ep = Endpoint {
            host: "127.0.0.1".into(),
            port: 1234,
            token: "a".repeat(32),
            origin: "s_1".into(),
            generation: 1,
        };
        let text = format!("{ep:?}");
        assert!(!text.contains("aaaaaaaa"), "{text}");
        assert!(text.contains("<redacted>"), "{text}");
    }

    #[test]
    fn status_parsing_reads_task_caps_and_table_target() {
        let status = json!({
            "seq": 3,
            "capabilities": {"pause": true, "resume": true, "revise": true, "cancel": false, "target_tracking": true},
            "task": {"id": "t1", "revision": 2, "phase": "running", "title": "Fill the form",
                     "verified_count": 1, "total": 3, "app": "Notepad", "mode": "background",
                     "started_at": 10.0, "updated_at": 12.0, "finished_at": null, "result_summary": ""},
            "steps": [{"action_id": "a1", "operation": "act:mcp", "status": "succeeded", "revision": 0, "evidence": {"count": 1}, "updated_at": 11.0}],
            "target": {"valid": true, "rect": [10, 20, 30, 40], "label": "Save", "window": "w1"},
            "desktop": {"revision": 7}
        });
        let task = task_of(&status).unwrap();
        assert_eq!(
            (task.id.as_str(), task.revision, task.phase.as_str()),
            ("t1", 2, "running")
        );
        assert_eq!(task.app.as_deref(), Some("Notepad"));
        assert_eq!(task.mode.as_deref(), Some("background"));
        assert_eq!(task.started_at, Some(10.0));
        assert_eq!(task.steps.len(), 1);
        assert_eq!(task.steps[0].status, "succeeded");
        let caps = caps_of(&status);
        assert!(caps.pause && caps.resume && caps.revise && !caps.cancel && caps.target_tracking);
        let ann = target_annotation(&status).unwrap();
        assert_eq!(ann["annotation_id"], "target-t1");
        assert_eq!(ann["label"], "Save");
        // With a follow annotation id the status target updates that same entry.
        let with_id = json!({
            "task": {"id": "t1", "revision": 1, "phase": "running"},
            "target": {"valid": true, "rect": [10, 20, 30, 40], "label": "Save", "annotation_id": "a-1", "window": "w1"}
        });
        let ann = target_annotation(&with_id).unwrap();
        assert_eq!(ann["annotation_id"], "a-1");
        assert!(!terminal("running") && terminal("done") && terminal("cancelled"));
    }

    #[test]
    fn invalid_targets_are_not_annotated() {
        let status = json!({
            "task": {"id": "t1", "revision": 1, "phase": "running"},
            "target": {"valid": false, "rect": [10, 20, 30, 40]}
        });
        assert!(target_annotation(&status).is_none());
        let misshapen = json!({
            "task": {"id": "t1", "revision": 1, "phase": "running"},
            "target": {"valid": true, "rect": [10, 20, 0, 40]}
        });
        assert!(target_annotation(&misshapen).is_none());
    }

    #[test]
    fn presentation_events_translate_to_bounded_overlay_commands() {
        let started = json!({
            "kind": "action.started", "seq": 7, "session_generation": 4,
            "action_id": "act_1",
            "target": {"entity_id": "el_1", "window_id": "win_1", "state_revision": 3,
                       "rect": {"x": 10, "y": 20, "w": 80, "h": 30}, "coordinate_space": "global_physical_px", "visible": true},
            "presentation": {"label": "正在填写", "ttl_ms": 900}
        });
        let cmd = presentation_overlay_command("action.started", &started).unwrap();
        assert_eq!(cmd["op"], "upsert");
        assert_eq!(cmd["annotation_id"], "action-act_1");
        assert_eq!(cmd["kind"], "pointer");
        assert_eq!(cmd["category"], "action");
        assert_eq!(cmd["generation"], 4);
        assert_eq!(cmd["seq"], 7);
        assert_eq!(cmd["rect"]["w"], 80);
        let mut hidden = started.clone();
        hidden["target"]["visible"] = json!(false);
        assert!(presentation_overlay_command("action.started", &hidden).is_none());
        let mut verified = started.clone();
        verified["kind"] = json!("action.result");
        verified["outcome"] = json!("verified");
        let cmd = presentation_overlay_command("action.result", &verified).unwrap();
        assert_eq!(cmd["style"], "success");
        assert_eq!(cmd["kind"], "outline");
        let mut failed = verified.clone();
        failed["outcome"] = json!("failed");
        assert_eq!(
            presentation_overlay_command("action.result", &failed).unwrap()["style"],
            "danger"
        );
        let mut missing = failed.clone();
        missing["target"]["rect"] = Value::Null;
        assert_eq!(
            presentation_overlay_command("action.result", &missing).unwrap()["op"],
            "remove"
        );
        let ann = json!({
            "kind": "annotation.upsert", "seq": 9, "session_generation": 4,
            "annotation": {"annotation_id": "ann-el_1", "rect": {"x": 1, "y": 2, "w": 30, "h": 40},
                           "label": "可能有问题", "style": "warning", "kind": "arrow", "ttl_ms": 4000,
                           "generation": 4, "seq": 9}
        });
        let cmd = presentation_overlay_command("annotation.upsert", &ann).unwrap();
        assert_eq!(cmd["kind"], "arrow");
        assert_eq!(cmd["label"], "可能有问题");
        assert_eq!(cmd["category"], "annotation");
        assert_eq!(presentation_overlay_command("unknown.kind", &ann), None);
    }

    // ---------------------------------------------------------------- V3 events
    use std::collections::VecDeque;
    use std::net::{TcpListener, TcpStream};
    use std::thread;

    struct FakeShared {
        snapshot: String,
        since: VecDeque<String>,
        snapshot_calls: usize,
        since_seen: Vec<u64>,
    }

    struct FakeServer {
        port: u16,
        shared: Arc<Mutex<FakeShared>>,
        stop: Arc<AtomicBool>,
        join: Option<thread::JoinHandle<()>>,
    }

    fn ok_line(value: Value) -> String {
        json!({"ok": true, "value": value}).to_string()
    }

    fn env(seq: u64, kind: &str, task_id: Value, revision: Value, attempt_id: Value, payload: Value) -> Value {
        json!({
            "schema_version": 1,
            "event_id": format!("evt_{seq}"),
            "seq": seq,
            "session_id": "s_1",
            "task_id": task_id,
            "revision": revision,
            "attempt_id": attempt_id,
            "monotonic_ms": 1000.0 + seq as f64,
            "utc_ms": 2000.0 + seq as f64,
            "kind": kind,
            "payload": payload,
        })
    }

    fn snapshot(seq: u64, first_seq: u64, events: Vec<Value>) -> Value {
        json!({
            "schema_version": 1,
            "session_id": "s_1",
            "seq": seq,
            "first_seq": first_seq,
            "events": events,
        })
    }

    fn handle_fake_conn(mut stream: TcpStream, shared: &Arc<Mutex<FakeShared>>) {
        stream.set_read_timeout(Some(Duration::from_millis(800))).ok();
        let mut reader = BufReader::new(match stream.try_clone() {
            Ok(s) => s,
            Err(_) => return,
        });
        let mut line = String::new();
        if reader.read_line(&mut line).is_err() || line.trim().is_empty() {
            return;
        }
        let Ok(req) = serde_json::from_str::<Value>(line.trim()) else {
            return;
        };
        let op = req.get("op").and_then(Value::as_str).unwrap_or("");
        let response = match op {
            "status" => ok_line(json!({
                "seq": 1,
                "capabilities": {"pause": true, "resume": true, "revise": true, "cancel": true, "target_tracking": false},
                "task": null,
                "steps": [],
            })),
            "watch" => ok_line(json!({"seq": 0, "events": []})),
            "events_snapshot" => {
                let mut s = shared.lock().unwrap();
                s.snapshot_calls += 1;
                s.snapshot.clone()
            }
            "events_since" => {
                let since = req.get("since").and_then(Value::as_u64).unwrap_or(u64::MAX);
                let mut s = shared.lock().unwrap();
                s.since_seen.push(since);
                s.since.pop_front().unwrap_or_else(|| {
                    ok_line(json!({
                        "schema_version": 1,
                        "session_id": "s_1",
                        "from_seq": since,
                        "seq": since,
                        "events": [],
                        "resync_required": false,
                    }))
                })
            }
            _ => json!({"ok": false, "kind": "invalid", "error": "unknown op"}).to_string(),
        };
        let _ = stream.write_all(response.as_bytes());
        let _ = stream.write_all(b"\n");
        let _ = stream.flush();
    }

    impl FakeServer {
        fn start(snapshot_value: Value) -> FakeServer {
            let listener = TcpListener::bind(("127.0.0.1", 0)).expect("fake control entry bind");
            listener.set_nonblocking(true).expect("fake control entry nonblocking");
            let port = listener.local_addr().unwrap().port();
            let shared = Arc::new(Mutex::new(FakeShared {
                snapshot: ok_line(snapshot_value),
                since: VecDeque::new(),
                snapshot_calls: 0,
                since_seen: Vec::new(),
            }));
            let stop = Arc::new(AtomicBool::new(false));
            let st = Arc::clone(&shared);
            let sp = Arc::clone(&stop);
            let join = thread::spawn(move || {
                while !sp.load(Ordering::Relaxed) {
                    match listener.accept() {
                        Ok((stream, _)) => handle_fake_conn(stream, &st),
                        Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                            thread::sleep(Duration::from_millis(2));
                        }
                        Err(_) => break,
                    }
                }
            });
            FakeServer {
                port,
                shared,
                stop,
                join: Some(join),
            }
        }

        fn endpoint(&self, generation: u64) -> Endpoint {
            Endpoint {
                host: "127.0.0.1".into(),
                port: self.port,
                token: "t".repeat(32),
                origin: "s_1".into(),
                generation,
            }
        }

        fn set_snapshot(&self, value: Value) {
            self.shared.lock().unwrap().snapshot = ok_line(value);
        }

        fn set_snapshot_raw(&self, raw: String) {
            self.shared.lock().unwrap().snapshot = raw;
        }

        fn push_since(&self, value: Value) {
            self.shared.lock().unwrap().since.push_back(ok_line(value));
        }

        fn push_since_raw(&self, raw: String) {
            self.shared.lock().unwrap().since.push_back(raw);
        }

        fn since_seen(&self) -> Vec<u64> {
            self.shared.lock().unwrap().since_seen.clone()
        }

        fn snapshot_calls(&self) -> usize {
            self.shared.lock().unwrap().snapshot_calls
        }
    }

    impl Drop for FakeServer {
        fn drop(&mut self) {
            self.stop.store(true, Ordering::Relaxed);
            if let Some(j) = self.join.take() {
                let _ = j.join();
            }
        }
    }

    fn recv_events(
        rx: &Receiver<UiCommand>,
        timeout: Duration,
        pred: impl Fn(&[Value], u64, u64) -> bool,
    ) -> Option<(Vec<Value>, u64, u64)> {
        let deadline = Instant::now() + timeout;
        loop {
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return None;
            }
            match rx.recv_timeout(left.min(Duration::from_millis(50))) {
                Ok(UiCommand::PublishEvents {
                    events,
                    seq,
                    resync_count,
                }) if pred(&events, seq, resync_count) => return Some((events, seq, resync_count)),
                Ok(_) => continue,
                Err(RecvTimeoutError::Timeout) => continue,
                Err(RecvTimeoutError::Disconnected) => return None,
            }
        }
    }

    fn wait_for_snapshot_calls(server: &FakeServer, at_least: usize, timeout: Duration) -> bool {
        let deadline = Instant::now() + timeout;
        while Instant::now() < deadline {
            if server.snapshot_calls() >= at_least {
                return true;
            }
            thread::sleep(Duration::from_millis(10));
        }
        false
    }

    #[test]
    fn event_sanitizer_drops_secrets_keys_and_raw_paths() {
        let raw = env(
            7,
            "action.result",
            json!("t1"),
            json!(2),
            json!("attempt-1234567890ab"),
            json!({
                "outcome": "verified",
                "label": "Click Save",
                "token": "sk-live-secret",
                "api_key": "another-secret",
                "password": "hunter2",
                "file": "C:\\Users\\alice\\secret.txt",
                "note": "saved to C:\\Users\\alice\\Desktop\\x.txt",
                "nested": {"authorization": "Bearer abc", "ok": true, "secret_value": "shh"},
            }),
        );
        let clean = sanitize_event(&raw).unwrap();
        assert_eq!(clean["schema_version"], 1);
        assert_eq!(clean["seq"], 7);
        assert_eq!(clean["kind"], "action.result");
        assert_eq!(clean["task_id"], "t1");
        assert_eq!(clean["revision"], 2);
        assert_eq!(clean["attempt_id"], "attempt-1234567890ab");
        let payload = clean["payload"].as_object().unwrap();
        assert_eq!(payload.get("outcome"), Some(&json!("verified")));
        assert_eq!(payload.get("label"), Some(&json!("Click Save")));
        for forbidden in ["token", "api_key", "password", "file", "secret_value"] {
            assert!(
                !payload.contains_key(forbidden),
                "secret key {forbidden} leaked: {payload:?}"
            );
        }
        assert_eq!(payload.get("note"), Some(&json!("[redacted]")));
        assert!(payload["nested"].get("authorization").is_none());
        assert_eq!(payload["nested"]["ok"], json!(true));
        let text = clean.to_string();
        assert!(!text.contains("secret.txt") && !text.contains("sk-live") && !text.contains("hunter2"));
        // Execution events need an attempt identity; malformed envelopes fail.
        let mut no_attempt = raw.clone();
        no_attempt["attempt_id"] = Value::Null;
        assert!(sanitize_event(&no_attempt).is_err());
        let mut bad_schema = raw.clone();
        bad_schema["schema_version"] = json!(2);
        assert!(sanitize_event(&bad_schema).is_err());
        let mut bad_kind = raw;
        bad_kind["kind"] = json!("action started / nope");
        assert!(sanitize_event(&bad_kind).is_err());
    }

    #[test]
    fn bridge_events_snapshot_delta_resync_and_endpoint_replacement() {
        let server_a = FakeServer::start(snapshot(
            2,
            1,
            vec![
                env(
                    1,
                    "task.updated",
                    json!("t1"),
                    json!(1),
                    Value::Null,
                    json!({"phase": "running", "token": "sk-hidden-token", "api_key": "hidden-key",
                           "file": "C:\\Users\\me\\private.txt", "label": "Start task"}),
                ),
                env(
                    2,
                    "action.started",
                    json!("t1"),
                    json!(1),
                    json!("attempt-abcdef123456"),
                    json!({"action_id": "a1", "action": "click", "label": "Click Save", "path": "/home/me/x"}),
                ),
            ],
        ));
        let (session_tx, session_rx) = std::sync::mpsc::channel();
        let (_control_tx, control_rx) = std::sync::mpsc::channel::<ControlRequest>();
        let (runtime_tx, runtime_rx) = std::sync::mpsc::channel();
        let bridge = Bridge::start(session_tx, control_rx, runtime_rx).unwrap();
        runtime_tx.send(BridgeUpdate::Ready(server_a.endpoint(1))).unwrap();

        let (events, seq, resyncs) =
            recv_events(&session_rx, Duration::from_secs(5), |e, s, _| !e.is_empty() && s == 2)
                .expect("snapshot applied");
        assert_eq!((events.len(), seq, resyncs), (2, 2, 0));
        assert_eq!(events[0]["kind"], "task.updated");
        assert_eq!(events[1]["kind"], "action.started");
        assert_eq!(events[1]["attempt_id"], "attempt-abcdef123456");
        let text = Value::Array(events.clone()).to_string();
        assert!(!text.contains("sk-hidden-token"), "{text}");
        assert!(!text.contains("hidden-key"), "{text}");
        assert!(!text.contains("private.txt"), "{text}");
        assert!(!text.contains("/home/me/x"), "{text}");
        assert_eq!(events[0]["payload"]["label"], "Start task");

        // Delta from cursor 2.
        server_a.push_since(json!({
            "schema_version": 1,
            "session_id": "s_1",
            "from_seq": 2,
            "seq": 4,
            "events": [
                env(3, "entity.updated", json!("t1"), json!(1), Value::Null, json!({"entity_id": "e1"})),
                env(4, "control.revoked", json!("t1"), json!(2), Value::Null, json!({"reason": "user"})),
            ],
            "resync_required": false,
        }));
        let (events, seq, resyncs) = recv_events(&session_rx, Duration::from_secs(5), |e, s, _| {
            !e.is_empty() && s == 4 && e.len() == 4
        })
        .expect("delta applied");
        assert_eq!((events.len(), seq, resyncs), (4, 4, 0));
        assert_eq!(events[2]["kind"], "entity.updated");
        assert_eq!(events[3]["kind"], "control.revoked");
        assert!(
            server_a.since_seen().contains(&2),
            "since carried the cursor: {:?}",
            server_a.since_seen()
        );

        // A gap answer asks for a resync; the list is replaced from snapshot.
        server_a.push_since(json!({
            "schema_version": 1,
            "session_id": "s_1",
            "from_seq": 4,
            "seq": 6,
            "events": [],
            "resync_required": true,
            "snapshot": snapshot(6, 6, vec![env(
                6,
                "speech.final",
                json!("t1"),
                json!(2),
                Value::Null,
                json!({"text": "Hello there", "interrupted": false}),
            )]),
        }));
        let (events, seq, resyncs) = recv_events(&session_rx, Duration::from_secs(5), |e, s, r| {
            s == 6 && r == 1 && e.len() == 1
        })
        .expect("resync replaced the list");
        assert_eq!((events.len(), seq, resyncs), (1, 6, 1));
        assert_eq!(events[0]["kind"], "speech.final");
        assert_eq!(events[0]["payload"]["text"], "Hello there");
        assert!(server_a.since_seen().contains(&4));

        // A new endpoint generation starts a fresh event list and cursor.
        let server_b = FakeServer::start(snapshot(
            1,
            1,
            vec![env(
                1,
                "speech.partial",
                Value::Null,
                Value::Null,
                Value::Null,
                json!({"text": "Hi"}),
            )],
        ));
        runtime_tx.send(BridgeUpdate::Ready(server_b.endpoint(2))).unwrap();
        let (events, seq, resyncs) = recv_events(&session_rx, Duration::from_secs(5), |e, s, r| {
            s == 1 && r == 0 && e.len() == 1
        })
        .expect("new generation snapshot");
        assert_eq!(events[0]["kind"], "speech.partial");
        assert_eq!((seq, resyncs), (1, 0));
        assert!(wait_for_snapshot_calls(&server_b, 1, Duration::from_secs(3)));
        // The old generation's cursor (6) was never sent to the new endpoint.
        assert!(
            server_b.since_seen().iter().all(|&s| s <= 1),
            "old cursor leaked into the new generation: {:?}",
            server_b.since_seen()
        );
        bridge.stop();
        drop(runtime_tx);
    }

    #[test]
    fn bridge_events_fail_closed_on_malformed_and_out_of_order_answers() {
        let server = FakeServer::start(snapshot(
            1,
            1,
            vec![env(
                1,
                "task.updated",
                json!("t1"),
                json!(1),
                Value::Null,
                json!({"phase": "running"}),
            )],
        ));
        let (session_tx, session_rx) = std::sync::mpsc::channel();
        let (_control_tx, control_rx) = std::sync::mpsc::channel::<ControlRequest>();
        let (runtime_tx, runtime_rx) = std::sync::mpsc::channel();
        let bridge = Bridge::start(session_tx, control_rx, runtime_rx).unwrap();
        runtime_tx.send(BridgeUpdate::Ready(server.endpoint(1))).unwrap();
        let (events, seq, resyncs) =
            recv_events(&session_rx, Duration::from_secs(5), |e, s, _| !e.is_empty() && s == 1)
                .expect("initial snapshot");
        assert_eq!((events.len(), seq, resyncs), (1, 1, 0));

        // 1. Undecodable response: clear the list, never keep stale events.
        server.set_snapshot(snapshot(
            2,
            2,
            vec![env(
                2,
                "task.updated",
                json!("t1"),
                json!(2),
                Value::Null,
                json!({"phase": "running"}),
            )],
        ));
        server.push_since_raw("this is not json".into());
        recv_events(&session_rx, Duration::from_secs(5), |e, s, _| e.is_empty() && s == 0)
            .expect("malformed delta clears the list");
        let (events, seq, _) = recv_events(&session_rx, Duration::from_secs(5), |e, s, _| !e.is_empty() && s == 2)
            .expect("snapshot recovers after malformed delta");
        assert_eq!((events.len(), seq), (1, 2));
        assert_eq!(events[0]["seq"], 2);

        // 2. Malformed snapshot (out-of-order events) plus an out-of-order
        // delta: fail closed, stay empty, then recover from a valid snapshot.
        server.set_snapshot(snapshot(
            2,
            1,
            vec![
                env(2, "task.updated", json!("t1"), json!(2), Value::Null, json!({})),
                env(1, "task.updated", json!("t1"), json!(1), Value::Null, json!({})),
            ],
        ));
        server.push_since(json!({
            "schema_version": 1,
            "from_seq": 2,
            "seq": 4,
            "events": [env(4, "task.updated", json!("t1"), json!(4), Value::Null, json!({}))],
            "resync_required": false,
        }));
        recv_events(&session_rx, Duration::from_secs(5), |e, s, _| e.is_empty() && s == 0)
            .expect("gap delta clears the list");
        let before = server.snapshot_calls();
        assert!(wait_for_snapshot_calls(&server, before + 1, Duration::from_secs(3)));
        // The malformed snapshot failed closed too (still empty). Give the
        // next poll a valid snapshot to recover from.
        server.set_snapshot(snapshot(
            4,
            4,
            vec![env(4, "task.updated", json!("t1"), json!(4), Value::Null, json!({}))],
        ));
        let (events, seq, _) = recv_events(&session_rx, Duration::from_secs(5), |e, s, _| {
            !e.is_empty() && s == 4 && e[0]["seq"] == 4
        })
        .expect("recovery snapshot after malformed snapshot");
        assert_eq!((events.len(), seq), (1, 4));

        // 3. Out-of-order delta (skips seq 5) clears the list and resyncs.
        server.set_snapshot(snapshot(
            5,
            5,
            vec![env(5, "control.revoked", json!("t1"), json!(5), Value::Null, json!({}))],
        ));
        server.push_since(json!({
            "schema_version": 1,
            "from_seq": 4,
            "seq": 6,
            "events": [env(6, "control.revoked", json!("t1"), json!(6), Value::Null, json!({}))],
            "resync_required": false,
        }));
        recv_events(&session_rx, Duration::from_secs(5), |e, s, _| e.is_empty() && s == 0)
            .expect("out-of-order delta clears the list");
        let (events, seq, _) = recv_events(&session_rx, Duration::from_secs(5), |e, s, _| !e.is_empty() && s == 5)
            .expect("recovery snapshot after out-of-order delta");
        assert_eq!((events.len(), seq), (1, 5));

        // 4. A malformed envelope (execution event without an attempt
        // identity) also fails closed.
        server.set_snapshot(snapshot(
            6,
            6,
            vec![env(
                6,
                "action.result",
                json!("t1"),
                json!(6),
                json!("attempt-1"),
                json!({"outcome": "verified"}),
            )],
        ));
        server.push_since(json!({
            "schema_version": 1,
            "from_seq": 5,
            "seq": 6,
            "events": [env(6, "action.started", json!("t1"), json!(6), Value::Null, json!({"action": "click"}))],
            "resync_required": false,
        }));
        recv_events(&session_rx, Duration::from_secs(5), |e, s, _| e.is_empty() && s == 0)
            .expect("malformed envelope clears the list");
        let (events, seq, _) = recv_events(&session_rx, Duration::from_secs(5), |e, s, _| !e.is_empty() && s == 6)
            .expect("recovery snapshot after malformed envelope");
        assert_eq!(events[0]["kind"], "action.result");
        assert_eq!(seq, 6);

        // 5. A resync flag without its snapshot is malformed too; the bridge
        // still recovers with a fresh snapshot on the next poll.
        server.set_snapshot(snapshot(
            7,
            7,
            vec![env(
                7,
                "speech.final",
                Value::Null,
                Value::Null,
                Value::Null,
                json!({"text": "Done"}),
            )],
        ));
        server.push_since(json!({
            "schema_version": 1,
            "from_seq": 6,
            "seq": 7,
            "events": [],
            "resync_required": true,
        }));
        recv_events(&session_rx, Duration::from_secs(5), |e, s, _| e.is_empty() && s == 0)
            .expect("resync without snapshot clears the list");
        let (events, seq, _) = recv_events(&session_rx, Duration::from_secs(5), |e, s, _| !e.is_empty() && s == 7)
            .expect("recovers after malformed resync");
        assert_eq!(events.len(), 1);
        assert_eq!(events[0]["kind"], "speech.final");
        assert_eq!(seq, 7);
        bridge.stop();
        drop(runtime_tx);
    }
}
