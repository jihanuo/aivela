//! Host-owned voice state. The WebViews submit a hint, never task authority.
use crate::{UiState, audio::Mic, collaboration::field, effective_mode, interaction::Interaction, session::UiCommand};
use serde_json::{Value, json};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::Sender;
use std::time::Instant;

static SEQUENCE: AtomicU64 = AtomicU64::new(1);
static CLOCK: std::sync::OnceLock<Instant> = std::sync::OnceLock::new();

pub struct Voice {
    pub raw: Value,
    pub epoch: u64,
    pub owner: String,
    pub started: Instant,
    pub bound: bool,
    pub draft: bool,
    pub command_id: String,
    quick: Value,
    center: Value,
    seq: Option<u64>,
}
impl Default for Voice {
    fn default() -> Self {
        Self {
            raw: json!({"phase":"idle","hold":"none","pause_reasons":[],"devices":[],"selected_device":"default",
                        "testing":false,"live":false,"error":null}),
            epoch: 0,
            owner: String::new(),
            started: Instant::now(),
            bound: false,
            draft: false,
            command_id: String::new(),
            quick: Value::Null,
            center: Value::Null,
            seq: None,
        }
    }
}
impl Voice {
    pub fn active(&self) -> bool {
        matches!(field(&self.raw, "phase"), "binding" | "recording" | "finalizing")
    }
    pub fn busy(&self) -> bool {
        self.active() || self.raw["phase"] == "draft" || self.raw["testing"] == true
    }
    pub fn reset(&mut self) {
        let mut new = Voice::default();
        for key in ["devices", "selected_device"] {
            new.raw[key] = self.raw[key].take();
        }
        *self = new;
    }
    pub fn clear(&mut self) {
        self.raw["phase"] = json!("idle");
        for key in ["utterance_id", "task_id", "revision", "partial", "final", "error"] {
            self.raw[key] = Value::Null;
        }
        self.bound = false;
        self.owner.clear();
        self.seq = None;
    }
    pub fn fail(&mut self, reason: &str) {
        self.raw["error"] = json!(reason);
        self.raw["partial"] = Value::Null;
        self.raw["phase"] = json!(if reason == "cancelled" { "cancelled" } else { "error" });
        self.owner.clear();
    }
    pub fn context(&mut self, data: Value) {
        if data["surface"] == "center" {
            self.center = data;
        } else {
            self.quick = data;
        }
    }
    pub fn update(&mut self, data: &Value) {
        if data["takeover"] == true {
            self.raw["hold"] = json!("pending");
            return;
        }
        if !self.active() || self.raw["utterance_id"] != data["utterance_id"] {
            return;
        }
        if data["dispatch_blocked"].is_boolean() {
            if data["task_id"] != self.raw["task_id"] || data["revision"] != self.raw["revision"] {
                return;
            }
            if self.raw["task_id"].is_null() {
                return;
            }
            self.raw["hold"] = json!(if data["writer_in_flight"] == true {
                "in_flight"
            } else if data["dispatch_blocked"] == true {
                "blocked"
            } else {
                "unknown"
            });
            return;
        }
        let Some(seq) = data["seq"].as_u64() else {
            return;
        };
        if self.seq.is_some_and(|prev| seq <= prev) {
            return;
        }
        self.seq = Some(seq);
        let text = field(data, "text");
        if text.chars().count() > 4000 {
            self.fail("transcript_too_long");
            return;
        }
        match field(data, "kind") {
            "partial" => self.raw["partial"] = json!(text),
            "final" if self.raw["phase"] == "finalizing" => {
                self.raw["partial"] = Value::Null;
                self.raw["final"] = json!(text);
                self.raw["phase"] = json!(match field(data, "outcome") {
                    "submitted" | "applied" | "queued" | "status" => "submitted",
                    "cancelled" => "cancelled",
                    _ if !text.is_empty() => "draft",
                    _ => "error",
                });
                if self.raw["phase"] != "draft" {
                    self.raw["final"] = Value::Null;
                }
                self.raw["error"] = data["error"].clone();
                self.owner.clear();
            }
            "error" if !text.is_empty() && self.raw["phase"] == "finalizing" => {
                self.raw["partial"] = Value::Null;
                self.raw["final"] = json!(text);
                self.raw["phase"] = json!("draft");
                self.raw["error"] = json!("unconfirmed");
                self.owner.clear();
            }
            "error" => self.fail("transcription_failed"),
            _ => {}
        }
    }
    pub fn status(&mut self, status: &Value) {
        if status["capabilities"].is_null() && self.raw["hold"] != "none" {
            self.raw["hold"] = json!("unknown");
        }
        if matches!(
            field(status, "phase"),
            "done" | "completed" | "failed" | "cancelled" | "canceled" | "stopped" | "aborted" | "succeeded"
        ) {
            self.raw["pause_reasons"] = json!([]);
            self.raw["hold"] = json!("none");
            return;
        }
        if let Some(list) = status["pause_reasons"].as_array() {
            let previously_held = self.raw["pause_reasons"].as_array().is_some_and(|r| !r.is_empty());
            self.raw["pause_reasons"] = json!(list);
            if !list.is_empty() || status["dispatch_blocked"] == true {
                self.raw["hold"] = json!(if status["writer_in_flight"] == true {
                    "in_flight"
                } else {
                    "blocked"
                });
            } else if previously_held || !self.active() && status["dispatch_blocked"] == false {
                self.raw["hold"] = json!("none");
            }
        }
    }
}
pub fn open_device(tx: &Sender<UiCommand>, id: &str) -> Option<Mic> {
    let (a, l) = (tx.clone(), tx.clone());
    Mic::open(
        id,
        move |n, pcm| {
            let _ = a.send(UiCommand::AudioChunk(n, pcm));
        },
        move |v| {
            let _ = l.send(UiCommand::MicLevel(v));
        },
    )
    .ok()
}
pub fn devices() -> Value {
    Value::Array(
        Mic::devices()
            .into_iter()
            .map(|(id, label)| json!({"id":id,"label":label}))
            .collect(),
    )
}
pub fn begin(
    state: &mut UiState,
    interaction: &Interaction,
    data: &Value,
    owner: &str,
    mic: &Option<Mic>,
    tx: &Sender<UiCommand>,
) -> Result<(), &'static str> {
    let m = mic.as_ref().filter(|m| !m.failed()).ok_or("microphone_unavailable")?;
    let active = interaction.task().filter(|t| !t.phase.is_terminal());
    let generation = state.collaboration.voice_generation();
    let bound = state.collaboration.voice_bound() && crate::floating::ui_engine_is_next();
    if active.is_some() && !bound {
        return Err("voice_unavailable");
    }
    let voice = &mut state.voice;
    let hint = if owner == "hotkey" && voice.quick["session_generation"] == generation {
        &voice.quick
    } else {
        data
    };
    let intent = if hint["intent"] == "enqueue" || active.is_none() {
        "enqueue"
    } else {
        "revise"
    };
    if bound
        && (hint["session_generation"].is_number() && hint["session_generation"] != generation
            || hint["intent"] == "revise" && active.is_none()
            || hint["task_id"].is_string()
                && !active.is_some_and(|t| hint["task_id"] == t.id && hint["revision"].as_u64() == t.revision)
            || active.is_some_and(|t| t.revision.is_none()))
    {
        return Err("binding_changed");
    }
    let draft = hint["draft"] == true
        || voice.quick["draft"] == true
        || voice.center["draft"] == true
        || state.collaboration.pending_for_voice();
    let epoch = SEQUENCE.fetch_add(1, Ordering::Relaxed);
    let id = format!("u.{}.{}", std::process::id(), epoch);
    let task = active.map(|t| t.id.clone());
    let revision = active.and_then(|t| t.revision);
    let mut binding = Value::Null;
    if bound {
        binding = json!({"utterance_id":id,"command_id":format!("v.{}.{}",std::process::id(),epoch),
          "session_generation":generation,"source":"ptt","intent":intent,"draft":draft,
          "task_id":task,"revision":revision,"mode":effective_mode(&state.settings).as_str(),
          "scope":state.settings.private_app,"started_ms":CLOCK.get_or_init(Instant::now).elapsed().as_millis() as u64});
        if let Some(p) = crate::session::cursor_pos() {
            binding["pointer_xy"] = json!(p);
        }
    } else if draft {
        return Err("voice_unavailable");
    }
    voice.clear();
    voice.epoch = epoch;
    voice.bound = bound;
    voice.draft = draft;
    voice.command_id = field(&binding, "command_id").to_owned();
    voice.owner = owner.to_string();
    voice.raw["phase"] = json!("binding");
    voice.raw["hold"] = json!(if active.is_some() { "pending" } else { "none" });
    voice.raw["utterance_id"] = json!(id);
    voice.raw["intent"] = json!(intent);
    voice.raw["task_id"] = json!(task);
    voice.raw["revision"] = json!(revision);
    voice.started = Instant::now();
    tx.send(UiCommand::PttStart(epoch, binding))
        .map_err(|_| "connection_lost")?;
    if !m.begin(epoch) {
        let _ = tx.send(UiCommand::CancelRecording);
        return Err("device_failure");
    }
    state.ptt_error = None;
    Ok(())
}
pub fn finish(state: &mut UiState, mic: &Option<Mic>, tx: &Sender<UiCommand>, cancel: Option<&str>) {
    if let Some(m) = mic {
        m.stop();
    }
    let v = &mut state.voice;
    state.ptt = false;
    if let Some(reason) = cancel {
        v.fail(reason);
        let _ = tx.send(UiCommand::CancelRecording);
    } else {
        v.raw["phase"] = json!(if v.bound { "finalizing" } else { "idle" });
        v.started = Instant::now();
        let _ = tx.send(UiCommand::AudioEnd(v.epoch));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_current_ordered_final_can_complete_a_turn() {
        let mut v = Voice::default();
        v.raw = json!({"phase":"finalizing","utterance_id":"u.2","task_id":"A","revision":3});
        v.update(&json!({"utterance_id":"u.2","task_id":"B","revision":3,"dispatch_blocked":true}));
        assert_ne!(v.raw["hold"], "blocked");
        v.update(
            &json!({"utterance_id":"u.2","task_id":"A","revision":3,"dispatch_blocked":true,"writer_in_flight":true}),
        );
        assert_eq!(v.raw["hold"], "in_flight");
        let msg =
            |id: &str, n: u64, k: &str, t: &str| json!({"utterance_id":id,"seq":n,"kind":k,"text":t,"outcome":"draft"});
        v.update(&msg("u.2", 5, "partial", "12"));
        v.update(&msg("u.2", 4, "final", "123"));
        v.update(&msg("u.1", 12, "final", "1234"));
        assert_eq!(v.raw["partial"], "12");
        v.update(&msg("u.2", 6, "final", "120"));
        v.update(&msg("u.2", 7, "final", "9"));
        assert_eq!(v.raw["final"], "120");
        assert!(v.busy());
    }
    #[test]
    fn device_error_rejects_late_final_and_does_not_clear_other_holds() {
        let mut v = Voice::default();
        v.raw = json!({"phase":"recording","utterance_id":"u.5","hold":"blocked"});
        v.status(&json!({"pause_reasons":["user_takeover","manual"],"dispatch_blocked":true}));
        v.fail("device_failure");
        v.update(&json!({"utterance_id":"u.5","seq":1,"kind":"final","outcome":"submitted","text":"x"}));
        assert_eq!(v.raw["phase"], "error");
        assert_eq!(v.raw["hold"], "blocked");
        assert_eq!(v.raw["pause_reasons"][0], "user_takeover");
    }
}
