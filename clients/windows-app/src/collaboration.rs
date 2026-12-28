//! Session-scoped projection for all three WebViews. No request bodies in snapshots.
use crate::interaction::{self, ControlKind, Interaction};
use crate::session::ExternalTask;
use serde_json::{Value, json};
use std::collections::HashSet;

/// Allocate only after the per-window deduplication check.
pub fn sequence(json: &str) -> String {
    use std::sync::atomic::{AtomicU64, Ordering};
    static SEQ: AtomicU64 = AtomicU64::new(1);
    format!(
        "{{\"snapshot_seq\":{},{}",
        SEQ.fetch_add(1, Ordering::Relaxed),
        &json[1..]
    )
}

#[derive(Default)]
pub struct View {
    generation: u64,
    remote: Value,
    seen: HashSet<String>,
    voice_ids: HashSet<String>,
    commands: Vec<Value>,
    receipts: Vec<Value>,
    pub history: Option<String>,
    pub navigation_seq: u64,
}

pub fn field<'a>(v: &'a Value, key: &str) -> &'a str {
    v.get(key).and_then(Value::as_str).unwrap_or("")
}

pub fn outcome(v: &Value, state: &str, message: &str) -> Value {
    json!({"command_id":v["command_id"],"intent":v["cmd"], "task_id":v.get("task_id"),
        "revision":v.get("revision"),"queue_id":v.get("queue_id"),"outcome":state,
        "error":if message.is_empty(){None}else{Some(message)}})
}

fn pending(v: &Value) -> bool {
    matches!(field(v, "outcome"), "sending" | "received" | "applying" | "unknown")
}

impl View {
    pub fn reset(&mut self, generation: u64) {
        *self = Self {
            generation,
            ..Default::default()
        };
    }
    pub fn sync(&mut self, generation: u64, mut data: Value) {
        if self.generation != generation {
            return;
        }
        if let Some(rows) = data["command_receipts"].take().as_array() {
            for r in rows {
                self.merge(generation, r.clone())
            }
        }
        // A task can finish and leave the queue entirely between two polls.
        if let Some(rows) = data["history"].take().as_array() {
            for row in rows {
                if let Some(task) = crate::control_bridge::task_of(&json!({"task":row})) {
                    self.remember(&task);
                }
            }
        }
        self.remote = data;
    }
    pub fn track_voice(&mut self, id: &str) {
        if !id.is_empty() && self.seen.insert(id.to_string()) {
            self.voice_ids.insert(id.to_string());
        }
    }
    pub fn merge(&mut self, generation: u64, row: Value) {
        if self.generation != generation {
            return;
        }
        let id = field(&row, "command_id");
        if !self.seen.contains(id) {
            return;
        }
        if self.voice_ids.remove(id) {
            if self.commands.len() >= 96 {
                if let Some(index) = self
                    .commands
                    .iter()
                    .position(|old| !pending(old) && field(old, "outcome") != "queued")
                {
                    self.commands.remove(index);
                }
            }
            self.commands.push(row);
            return;
        }
        if let Some(old) = self.commands.iter_mut().find(|v| field(v, "command_id") == id) {
            let prev = field(old, "outcome");
            let next = field(&row, "outcome");
            if !pending(old)
                && !(prev == "queued"
                    && matches!(
                        next,
                        "started" | "removed" | "failed" | "rejected" | "superseded" | "blocked"
                    ))
                && prev != "blocked"
            {
                return;
            }
            if prev == "applying" && matches!(next, "sending" | "received") {
                return;
            }
            *old = row;
        }
    }
    pub fn remember(&mut self, task: &ExternalTask) {
        if !matches!(
            task.phase.as_str(),
            "done"
                | "completed"
                | "succeeded"
                | "failed"
                | "cancelled"
                | "canceled"
                | "stopped"
                | "aborted"
                | "unknown"
        ) {
            return;
        }
        let summary = if task.phase == "failed" {
            &task.last_error
        } else {
            &task.result_summary
        };
        self.receipts.retain(|r| field(r, "task_id") != task.id);
        self.receipts.push(json!({"task_id":task.id,"revision":task.revision,
            "title":crate::control_bridge::sanitize_event_text(&task.title,120), "phase":task.phase,
            "summary":crate::control_bridge::sanitize_event_text(summary,500),
            "verified_count":task.verified_count,"total":task.total}));
        if self.receipts.len() > 30 {
            self.receipts.remove(0);
        }
    }
    pub fn voice_generation(&self) -> u64 {
        self.generation
    }
    pub fn voice_bound(&self) -> bool {
        self.generation != 0
            && self.remote["capabilities"]["bound_ptt_v1"] == true
            && self.remote["capabilities"]["write_hold_v1"] == true
            && self.remote["capabilities"]["command_receipts_v1"] == true
    }
    pub fn pending_for_voice(&self) -> bool {
        self.commands.iter().any(pending)
    }
    pub fn project(&self, v: &mut Value, mode: &str) {
        v["session_generation"] = json!(self.generation);
        v["effective_mode"] = json!(mode);
        v["navigation_seq"] = json!(self.navigation_seq);
        v["history_task_id"] = json!(self.history);
        v["command_receipts"] = json!(self.commands);
        v["receipts"] = json!(self.receipts);
        v["queue"] = self.remote["queue"].clone();
        v["queue_paused"] = json!(self.remote["queue_paused"] == true);
        if !v["capabilities"].is_object() {
            v["capabilities"] = v["desktop"]["capabilities"].clone();
        }
        if !v["capabilities"].is_object() {
            v["capabilities"] = json!({});
        }
        for k in [
            "explicit_enqueue_v1",
            "command_receipts_v1",
            "queue_control_v1",
            "bound_ptt_v1",
            "write_hold_v1",
            "context_anchor_v1",
        ] {
            v["capabilities"][k] = json!(self.generation != 0 && self.remote["capabilities"][k] == true);
        }
        v["capabilities"]["bound_ptt_v1"] = json!(self.voice_bound());
        for k in ["bound_live_available", "live_steer_v1"] {
            v["capabilities"][k] = json!(self.voice_bound() && self.remote["capabilities"][k] == true);
        }
    }
    pub fn begin(&mut self, v: &Value, i: &Interaction, scope: &str, mode: &str) -> bool {
        let id = field(v, "command_id");
        if id.is_empty()
            || id.len() > 96
            || !id.bytes().all(|c| c.is_ascii_alphanumeric() || b"-_.".contains(&c))
            || !self.seen.insert(id.to_owned())
        {
            return false;
        }
        while self.commands.len() >= 96 {
            let Some(pos) = self
                .commands
                .iter()
                .position(|c| !pending(c) && field(c, "outcome") != "queued")
            else {
                break;
            };
            self.commands.remove(pos);
        }
        match self.validate(v, i, scope, mode) {
            Ok(()) => {
                self.commands.push(outcome(v, "sending", ""));
                true
            }
            Err(e) => {
                self.commands.push(outcome(v, "rejected", &e));
                false
            }
        }
    }
    fn validate(&self, v: &Value, i: &Interaction, scope: &str, mode: &str) -> Result<(), String> {
        let cmd = field(v, "cmd");
        if self.generation == 0 || v["session_generation"].as_u64() != Some(self.generation) {
            return Err("Session changed".into());
        }
        let caps = &self.remote["capabilities"];
        if caps["command_receipts_v1"] != true {
            return Err("Command receipts unavailable".into());
        }
        if matches!(cmd, "enqueue" | "revise")
            && (v["scope"].as_str() != Some(scope) || v["mode"].as_str() != Some(mode))
        {
            return Err("Scope or mode changed".into());
        }
        if cmd == "enqueue" {
            if caps["explicit_enqueue_v1"] != true
                || field(v, "text").trim().is_empty()
                || field(v, "text").chars().count() > 4000
                || v.get("replay").is_some_and(|x| !x.is_boolean())
            {
                return Err("New task unavailable or invalid".into());
            }
            return Ok(());
        }
        if matches!(cmd, "queue_remove" | "queue_clear" | "queue_resume") {
            if caps["queue_control_v1"] != true || (cmd == "queue_remove" && field(v, "queue_id").is_empty()) {
                return Err("Queue unavailable".into());
            }
            return Ok(());
        }
        let task = field(v, "task_id");
        let rev = v["revision"].as_u64().ok_or("Missing revision")?;
        if self
            .commands
            .iter()
            .any(|c| pending(c) && field(c, "task_id") == task && (cmd != "cancel" || field(c, "intent") == "cancel"))
        {
            return Err("A command is already pending".into());
        }
        let kind = match cmd {
            "revise" => return interaction::revise_allowed(i, task, rev, field(v, "instruction")).map(|_| ()),
            "pause" => ControlKind::Pause,
            "resume" => ControlKind::Resume,
            "cancel" => ControlKind::Cancel,
            _ => return Err("Unknown command".into()),
        };
        interaction::control_allowed(i, task, rev, kind).map(|_| ())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn late_ack_is_not_success_and_does_not_cross_generation() {
        let mut state = View::default();
        state.reset(3);
        state.seen.insert("x".into());
        let v = json!({"cmd":"revise","command_id":"x","task_id":"A","revision":2});
        state.commands.push(outcome(&v, "sending", ""));
        state.merge(3, outcome(&v, "applying", ""));
        state.merge(2, outcome(&v, "applied", ""));
        assert_eq!(state.commands[0]["outcome"], "applying");
        state.merge(3, outcome(&v, "superseded", ""));
        state.merge(3, outcome(&v, "applied", ""));
        assert_eq!(state.commands[0]["outcome"], "superseded");
        state.reset(4);
        assert!(state.commands.is_empty());
    }

    #[test]
    fn completed_between_polls_is_retained_once() {
        let mut state = View::default();
        state.reset(3);
        let data = json!({"history":[{"id":"a","revision":5,"phase":"completed","title":"password=secret","result_summary":"ok","steps":["private"]}]});
        state.sync(2, data.clone());
        assert!(state.receipts.is_empty());
        state.sync(3, data.clone());
        state.sync(3, data);
        assert_eq!(state.receipts.len(), 1);
        assert_eq!(state.receipts[0]["summary"], "ok");
        assert_eq!(state.receipts[0]["title"], "[redacted]");
        assert!(state.receipts[0].get("steps").is_none());
    }

    fn ready() -> (View, Interaction) {
        let mut view = View::default();
        view.reset(7);
        view.sync(
            7,
            json!({"capabilities":{"explicit_enqueue_v1":true,"command_receipts_v1":true,"queue_control_v1":true}}),
        );
        let mut i = Interaction::new();
        interaction::set_capabilities(&mut i, interaction::Capabilities::all());
        i.reduce(interaction::InteractionEvent::Task(interaction::TaskView {
            id: "A".into(),
            revision: Some(2),
            phase: interaction::TaskPhase::Running,
            title: "test".into(),
            verified_count: None,
            total: None,
            source: interaction::TaskSource::Aivela,
        }));
        (view, i)
    }

    #[test]
    fn bound_request_has_one_target_and_never_exposes_its_body() {
        let (mut view, i) = ready();
        let mut v = json!({"cmd":"revise","task_id":"A","revision":2,"command_id":"first","session_generation":7,"mode":"dry-run","scope":"","instruction":"SENSITIVE_TEST_SENTINEL"});
        assert!(view.begin(&v, &i, "", "dry-run"));
        assert!(!view.begin(&v, &i, "", "dry-run"));
        v["command_id"] = json!("second");
        assert!(!view.begin(&v, &i, "", "dry-run"));
        v["command_id"] = json!("stop");
        v["cmd"] = json!("cancel");
        assert!(view.begin(&v, &i, "", "dry-run"));
        let mut snap = json!({});
        view.project(&mut snap, "dry-run");
        assert!(!snap.to_string().contains("SENSITIVE_TEST_SENTINEL"));
        assert_eq!(snap["command_receipts"].as_array().unwrap().len(), 3);
    }

    #[test]
    fn stale_generation_scope_task_and_revision_are_refused() {
        let (mut view, i) = ready();
        for (k, bad) in [
            ("task_id", json!("B")),
            ("revision", json!(1)),
            ("session_generation", json!(6)),
            ("scope", json!("X")),
            ("mode", json!("drive")),
        ] {
            let mut v = json!({"cmd":"revise","task_id":"A","revision":2,"command_id":k,"session_generation":7,"mode":"dry-run","scope":"","instruction":"change"});
            v[k] = bad;
            assert!(!view.begin(&v, &i, "", "dry-run"), "{k}");
        }
    }

    #[test]
    fn queue_receipt_tracks_actual_start_and_survives_late_status() {
        let (mut view, i) = ready();
        let v = json!({"cmd":"enqueue","command_id":"e","session_generation":7,"mode":"dry-run","scope":"","text":"修改另一份合同"});
        assert!(view.begin(&v, &i, "", "dry-run"));
        for stage in ["queued", "started", "queued"] {
            view.merge(7, outcome(&v, stage, ""));
        }
        assert_eq!(view.commands[0]["outcome"], "started");
        let snap: Value = serde_json::from_str(&sequence(r#"{"mode":"dry-run"}"#)).unwrap();
        assert!(snap["snapshot_seq"].as_u64().unwrap() > 0);
    }
}
