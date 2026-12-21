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
        status: value.get("status").and_then(Value::as_str).unwrap_or("unknown").to_string(),
        revision: value.get("revision").and_then(Value::as_u64).unwrap_or(0),
        evidence: value.get("evidence").cloned(),
        updated_at: value.get("updated_at").and_then(Value::as_f64).unwrap_or(0.0),
    })
}

fn task_of(status: &Value) -> Option<ExternalTask> {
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
        result_summary: task.get("result_summary").and_then(Value::as_str).unwrap_or("").to_string(),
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
                            TaskOp::Pause => (
                                "pause",
                                json!({"task_id": req.task_id, "revision": req.revision}),
                            ),
                            TaskOp::Resume => (
                                "resume",
                                json!({"task_id": req.task_id, "revision": req.revision}),
                            ),
                            TaskOp::Cancel => (
                                "cancel",
                                json!({"task_id": req.task_id, "revision": req.revision}),
                            ),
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
                    let mut last_caps: Option<Capabilities> = None;
                    let mut last_task_key: Option<ExternalTask> = None;
                    let mut last_watch_seq: u64 = 0;
                    let mut last_annotation: Option<String> = None;
                    let mut failed = false;
                    let mut active = false;
                    let mut next_poll = Instant::now();

                    let publish_failure = |session_tx: &Sender<UiCommand>, last_annotation: &mut Option<String>| {
                        let _ = session_tx.send(UiCommand::PublishTask(None));
                        let _ = session_tx.send(UiCommand::PublishCapabilities(Capabilities::NONE));
                        if let Some(id) = last_annotation.take() {
                            let _ = session_tx.send(UiCommand::PublishAnnotation {
                                annotation_id: id,
                                update: None,
                            });
                        }
                    };

                    while !stop.load(Ordering::Relaxed) {
                        let wait = next_poll
                            .saturating_duration_since(Instant::now())
                            .min(Duration::from_millis(50));
                        match runtime_rx.recv_timeout(wait.max(Duration::from_millis(5))) {
                            Ok(BridgeUpdate::Ready(ep)) => {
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
                                    failed = false;
                                    active = false;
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
                                    publish_failure(&session_tx, &mut last_annotation);
                                    // Worker clears its own external_task on
                                    // runtime.stopped as well; a duplicate
                                    // PublishTask(None) is harmless.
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
                                let caps = caps_of(&status);
                                if last_caps != Some(caps) {
                                    let _ = session_tx.send(UiCommand::PublishCapabilities(caps));
                                    last_caps = Some(caps);
                                }
                                let task = task_of(&status);
                                let key = task.clone();
                                if key != last_task_key {
                                    let _ = session_tx.send(UiCommand::PublishTask(task.clone()));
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
                                                    _ => {}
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
                            }
                            Err(e) => {
                                if let Ok(mut slot) = last_error.lock() {
                                    *slot = Some(e);
                                }
                                let current = shared.lock().ok().and_then(|g| g.endpoint.clone());
                                if current.as_ref().map(|e| e.generation) == Some(ep.generation) && !failed {
                                    failed = true;
                                    last_caps = Some(Capabilities::NONE);
                                    last_task_key = None;
                                    active = false;
                                    publish_failure(&session_tx, &mut last_annotation);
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
        assert_eq!((task.id.as_str(), task.revision, task.phase.as_str()), ("t1", 2, "running"));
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
}
