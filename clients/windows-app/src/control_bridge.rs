//! The Aivela control bridge (V1.2, contract sections 11 and 12).
//!
//! The floating UI shows a real task only when this bridge has one. The
//! bridge talks to Aivela's own loopback task-control entry — the same
//! entry the MCP child uses, with the same per-run token — and does nothing
//! else: it never runs a command, never approves a confirmation and never
//! touches the desktop. It polls `status` on a thread of its own and hands
//! the result to the session worker as `UiCommand::PublishTask` /
//! `UiCommand::PublishCapabilities`, which is where the reducer reads it.
//!
//! ## Where the port and token come from
//!
//! `AIVELA_TASK_CONTROL_PORT` / `AIVELA_TASK_CONTROL_TOKEN` are the names the
//! Aivela brain already uses for its MCP child (see `aivela.integration.mcp`).
//! The app reads the same pair from its own environment, which lets an
//! operator hand them to the desktop app exactly as the brain hands them to
//! its child. When they are absent (the normal case today, because the
//! production bootstrap does not yet start the entry) the bridge reports
//! "unavailable" and the UI keeps Stop only: it does not pretend a task
//! control exists.
//!
//! ## Why polling
//!
//! The contract prefers a pushed event stream and allows a throttled,
//! authenticated status query until one exists (section 7.2). The Aivela
//! `watch` op is that query; the bridge reads `status` plus `watch` and
//! throttles to 500 ms when nothing is running, 250 ms while a task is.

use std::io::{BufRead, BufReader, Write};
use std::net::TcpStream;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::{Value, json};

use crate::session::{Capabilities, ExternalTask, UiCommand};

/// Environment names shared with `aivela.integration.mcp`.
const PORT_ENV: &str = "AIVELA_TASK_CONTROL_PORT";
const TOKEN_ENV: &str = "AIVELA_TASK_CONTROL_TOKEN";
/// The Brain session the entry is bound to; the entry refuses an unnamed call.
const ORIGIN_ENV: &str = "AIVELA_TASK_CONTROL_ORIGIN";

/// Poll interval while a task runs, and while none does.
const ACTIVE_INTERVAL: Duration = Duration::from_millis(250);
const IDLE_INTERVAL: Duration = Duration::from_millis(500);
/// One call's budget: the entry is loopback and answers at once.
const CALL_TIMEOUT: Duration = Duration::from_secs(3);

/// Where the bridge's readings are kept between polls.
pub struct Bridge {
    stop: Arc<AtomicBool>,
    /// The last answer, for diagnostics in the Manager's log.
    last_error: Arc<Mutex<Option<String>>>,
}

/// One authenticated call on a fresh short connection, the same protocol
/// `TaskControlClient` speaks: one JSON line in, one out.
fn call(port: u16, token: &str, origin: &str, op: &str, extra: Value) -> Result<Value, String> {
    let mut body = json!({ "op": op, "origin": origin, "token": token });
    if let (Some(dst), Some(src)) = (body.as_object_mut(), extra.as_object()) {
        for (k, v) in src {
            dst.insert(k.clone(), v.clone());
        }
    }
    let stream = TcpStream::connect(("127.0.0.1", port)).map_err(|e| format!("{op}: connect: {e}"))?;
    stream
        .set_read_timeout(Some(CALL_TIMEOUT))
        .and_then(|_| stream.set_write_timeout(Some(CALL_TIMEOUT)))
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
        Err(format!(
            "{op}: {}",
            value.get("error").and_then(Value::as_str).unwrap_or("refused")
        ))
    }
}

/// The published task from a `status` value, if the entry has one.
fn task_of(status: &Value) -> Option<ExternalTask> {
    let task = status.get("task")?.as_object()?;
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

impl Bridge {
    /// Start polling, when the environment names an entry. Returns `None`
    /// (with the reason) when it does not: the UI then runs without task
    /// control rather than with a fake one.
    pub fn start(session_tx: std::sync::mpsc::Sender<UiCommand>) -> Result<Bridge, String> {
        let port: u16 = std::env::var(PORT_ENV)
            .ok()
            .and_then(|v| v.parse().ok())
            .ok_or_else(|| format!("no task-control entry: {PORT_ENV} is not set"))?;
        let token = std::env::var(TOKEN_ENV)
            .ok()
            .filter(|t| !t.trim().is_empty())
            .ok_or_else(|| format!("no task-control entry: {TOKEN_ENV} is not set"))?;
        let origin = std::env::var(ORIGIN_ENV)
            .ok()
            .filter(|t| !t.trim().is_empty())
            .ok_or_else(|| format!("no task-control entry: {ORIGIN_ENV} is not set"))?;
        // One health call before claiming support: a dead port is "unavailable".
        call(port, &token, &origin, "health", json!({}))
            .map_err(|e| format!("task-control entry unusable: {e}"))?;

        let stop = Arc::new(AtomicBool::new(false));
        let last_error = Arc::new(Mutex::new(None));
        let (stop_thread, error_thread) = (Arc::clone(&stop), Arc::clone(&last_error));
        std::thread::Builder::new()
            .name("aivela-control-bridge".into())
            .spawn(move || {
                let mut last_task: Option<(String, u64)> = None;
                let mut was_active = false;
                while !stop_thread.load(Ordering::Relaxed) {
                    match call(port, &token, &origin, "status", json!({})) {
                        Ok(status) => {
                            if let Ok(mut slot) = error_thread.lock() {
                                *slot = None;
                            }
                            // Capabilities first: the Must/false set is what
                            // disables a button before a task is even known.
                            let caps = caps_of(&status);
                            let _ = session_tx.send(UiCommand::PublishCapabilities(caps));
                            let task = task_of(&status);
                            let key = task.as_ref().map(|t| (t.id.clone(), t.revision));
                            was_active = task
                                .as_ref()
                                .is_some_and(|t| !matches!(t.phase.as_str(), "done" | "failed" | "cancelled" | "stopped"));
                            let changed = key != last_task;
                            // Publish a task on change, and repeat it while it
                            // runs so a verified count that moved is followed.
                            let _ = session_tx.send(UiCommand::PublishTask(task));
                            last_task = if changed { key } else { last_task };
                        }
                        Err(e) => {
                            if let Ok(mut slot) = error_thread.lock() {
                                *slot = Some(e);
                            }
                            // The entry went away: withdraw the task and the
                            // capabilities instead of showing a stale one.
                            let _ = session_tx.send(UiCommand::PublishTask(None));
                            let _ = session_tx.send(UiCommand::PublishCapabilities(Capabilities::NONE));
                            last_task = None;
                        }
                    }
                    // Sleep in short steps so a stop request is honored at once.
                    let target = if was_active { ACTIVE_INTERVAL } else { IDLE_INTERVAL };
                    let deadline = std::time::Instant::now() + target;
                    while std::time::Instant::now() < deadline && !stop_thread.load(Ordering::Relaxed) {
                        std::thread::sleep(Duration::from_millis(25));
                    }
                }
            })
            .map_err(|e| format!("bridge thread: {e}"))?;
        Ok(Bridge { stop, last_error })
    }

    /// Ask the poll to stop. Called on quit, after the worker is shut down.
    pub fn stop(&self) {
        self.stop.store(true, Ordering::Relaxed);
    }

    /// The last poll error, for the Manager's log line.
    pub fn last_error(&self) -> Option<String> {
        self.last_error.lock().ok().and_then(|g| g.clone())
    }
}
