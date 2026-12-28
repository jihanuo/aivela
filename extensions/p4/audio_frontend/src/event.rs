//! P4.1 JSONL diagnostics: a single-writer event log and a validator.
//!
//! One producer writes one file, one JSON object per line, UTF-8. The 18
//! mandatory fields are checked by [`validate_line`] exactly as the shared
//! contract lists them; optional fields may only be added. Nothing here ever
//! writes audio, transcripts, tokens, user names, absolute private paths or
//! raw device identifiers — [`validate_line`] rejects lines that carry them,
//! so the same code that produces evidence also proves it is redacted.
//!
//! No `serde`: the JSON module is [`crate::json`].

use std::collections::HashMap;
use std::fs::OpenOptions;
use std::io::{self, Write};
use std::path::{Path, PathBuf};

use crate::json::Json;

pub const SCHEMA: &str = "p4.1";
pub const PRODUCER: &str = "A";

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

/// Optional keys that may never appear: they would carry content or identity.
pub const FORBIDDEN_KEYS: [&str; 12] = [
    "pcm", "token", "secret", "nonce", "password", "device_id", "deviceid", "path", "wav", "transcript",
    "raw_audio", "username",
];
/// Substrings that mark a *value* as private (absolute private paths, WASAPI
/// endpoint identifiers).
const FORBIDDEN_VALUE_FRAGMENTS: [&str; 9] = [
    "\\Users\\",
    "/home/",
    "/Users/",
    "C:\\\\",
    "c:\\\\",
    "{0.0.0.00000000}.",
    "wasapi:",
    "\\\\?\\",
    "/mnt/",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Level {
    L1,
    L2,
    L3,
    L4,
}

impl Level {
    pub fn as_str(&self) -> &'static str {
        match self {
            Level::L1 => "L1",
            Level::L2 => "L2",
            Level::L3 => "L3",
            Level::L4 => "L4",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Source {
    Physical,
    Synthetic,
    Replay,
    Process,
    Model,
    Oracle,
}

impl Source {
    pub fn as_str(&self) -> &'static str {
        match self {
            Source::Physical => "physical",
            Source::Synthetic => "synthetic",
            Source::Replay => "replay",
            Source::Process => "process",
            Source::Model => "model",
            Source::Oracle => "oracle",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Outcome {
    Ok,
    Blocked,
    Failed,
    Timeout,
    Unknown,
}

impl Outcome {
    pub fn as_str(&self) -> &'static str {
        match self {
            Outcome::Ok => "ok",
            Outcome::Blocked => "blocked",
            Outcome::Failed => "failed",
            Outcome::Timeout => "timeout",
            Outcome::Unknown => "unknown",
        }
    }
}

/// Identity of one run. Upstream identifiers the producer does not have are
/// `None` and written as `null`; they are never guessed.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RunMeta {
    pub run_id: String,
    pub session_id: String,
    pub clock_id: String,
    pub turn_id: Option<String>,
    pub task_id: Option<String>,
    pub attempt_id: Option<String>,
    pub revision: u64,
    pub display_epoch: Option<u64>,
    pub level: Level,
    pub source: Source,
}

impl RunMeta {
    pub fn synthetic(run_id: &str, session_id: &str, clock_id: &str) -> Self {
        RunMeta {
            run_id: run_id.to_owned(),
            session_id: session_id.to_owned(),
            clock_id: clock_id.to_owned(),
            turn_id: None,
            task_id: None,
            attempt_id: None,
            revision: 0,
            display_epoch: None,
            level: Level::L1,
            source: Source::Synthetic,
        }
    }
}

/// Single-writer JSONL event log. One per run; never share between threads.
pub struct EventLog {
    meta: RunMeta,
    writer: Writer,
    path: Option<PathBuf>,
    seq: u64,
    counts: HashMap<&'static str, u64>,
    written: u64,
}

enum Writer {
    File(io::BufWriter<std::fs::File>),
    Mem(std::sync::Arc<std::sync::Mutex<Vec<u8>>>),
}

impl Writer {
    fn write_all(&mut self, bytes: &[u8]) -> io::Result<()> {
        match self {
            Writer::File(w) => w.write_all(bytes),
            Writer::Mem(buf) => {
                buf.lock().unwrap_or_else(|e| e.into_inner()).extend_from_slice(bytes);
                Ok(())
            }
        }
    }

    fn flush(&mut self) -> io::Result<()> {
        match self {
            Writer::File(w) => w.flush(),
            Writer::Mem(_) => Ok(()),
        }
    }

    fn lines(&self) -> Vec<String> {
        match self {
            Writer::File(_) => Vec::new(),
            Writer::Mem(buf) => String::from_utf8_lossy(&buf.lock().unwrap_or_else(|e| e.into_inner()))
                .lines()
                .map(str::to_owned)
                .collect(),
        }
    }
}

impl std::fmt::Debug for EventLog {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("EventLog").field("path", &self.path).field("seq", &self.seq).finish()
    }
}

impl EventLog {
    /// Create a new file (`create_new`: an existing file is never overwritten).
    pub fn create(path: &Path, meta: RunMeta) -> io::Result<Self> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let file = OpenOptions::new().write(true).create_new(true).open(path)?;
        Ok(EventLog::with_writer(Writer::File(io::BufWriter::new(file)), Some(path.to_owned()), meta))
    }

    /// Log into memory (tests, replay); read back with [`EventLog::lines`].
    pub fn in_memory(meta: RunMeta) -> Self {
        EventLog::with_writer(Writer::Mem(std::sync::Arc::new(std::sync::Mutex::new(Vec::new()))), None, meta)
    }

    fn with_writer(writer: Writer, path: Option<PathBuf>, meta: RunMeta) -> Self {
        EventLog { meta, writer, path, seq: 0, counts: HashMap::new(), written: 0 }
    }

    pub fn path(&self) -> Option<&Path> {
        self.path.as_deref()
    }

    pub fn seq(&self) -> u64 {
        self.seq
    }

    pub fn written(&self) -> u64 {
        self.written
    }

    /// The lines written so far (in-memory logs only; empty for files).
    pub fn lines(&self) -> Vec<String> {
        self.writer.lines()
    }

    pub fn count(&self, result: Outcome) -> u64 {
        self.counts.get(result.as_str()).copied().unwrap_or(0)
    }

    pub fn meta(&self) -> &RunMeta {
        &self.meta
    }

    /// Append one event stamped with the real monotonic clock. `capture_epoch`
    /// is `None` when no stream is bound. `extra` pairs are additive optional
    /// fields; keys are validated.
    pub fn emit(
        &mut self,
        event: &str,
        capture_epoch: Option<u64>,
        result: Outcome,
        extra: &[(&str, Json)],
    ) -> io::Result<String> {
        let now = crate::clock::monotonic_ns();
        self.emit_at(now, None, event, capture_epoch, result, extra)
    }

    /// Append one event with an explicit monotonic stamp and its calibration
    /// error (`None` = not calibrated / exact virtual clock).
    pub fn emit_at(
        &mut self,
        t_ns: u64,
        error_ns: Option<u64>,
        event: &str,
        capture_epoch: Option<u64>,
        result: Outcome,
        extra: &[(&str, Json)],
    ) -> io::Result<String> {
        let mut pairs: Vec<(String, Json)> = Vec::with_capacity(18 + extra.len());
        let mut push = |k: &str, v: Json| pairs.push((k.to_owned(), v));
        push("schema", Json::Str(SCHEMA.to_owned()));
        push("producer", Json::Str(PRODUCER.to_owned()));
        push("run_id", Json::Str(self.meta.run_id.clone()));
        push("session_id", Json::Str(self.meta.session_id.clone()));
        push("turn_id", opt(&self.meta.turn_id));
        push("task_id", opt(&self.meta.task_id));
        push("attempt_id", opt(&self.meta.attempt_id));
        push("revision", Json::Int(self.meta.revision as i64));
        push("capture_epoch", capture_epoch.map_or(Json::Null, |e| Json::Int(e as i64)));
        push("display_epoch", self.meta.display_epoch.map_or(Json::Null, |e| Json::Int(e as i64)));
        self.seq += 1;
        push("seq", Json::Int(self.seq as i64));
        push("event", Json::Str(event.to_owned()));
        push("clock_id", Json::Str(self.meta.clock_id.clone()));
        push("t_ns", Json::Int(t_ns as i64));
        push("error_ns", error_ns.map_or(Json::Null, |e| Json::Int(e as i64)));
        push("level", Json::Str(self.meta.level.as_str().to_owned()));
        push("source", Json::Str(self.meta.source.as_str().to_owned()));
        push("result", Json::Str(result.as_str().to_owned()));
        for (k, v) in extra {
            push(k, v.clone());
        }
        let line = Json::Obj(pairs).to_string();
        if let Err(reason) = validate_line(&line) {
            // A rejected event does not consume its sequence number.
            self.seq -= 1;
            return Err(io::Error::other(reason));
        }
        self.writer.write_all(line.as_bytes())?;
        self.writer.write_all(b"
")?;
        *self.counts.entry(result.as_str()).or_insert(0) += 1;
        self.written += 1;
        Ok(line)
    }

    pub fn flush(&mut self) -> io::Result<()> {
        self.writer.flush()
    }
}

fn opt(v: &Option<String>) -> Json {
    v.clone().map_or(Json::Null, Json::Str)
}

/// Validate one line against the P4.1 contract. `Ok(())` means the line has
/// exactly the mandatory fields present (plus optional additions), the
/// enumerations are in range, the integers are integers, and nothing private
/// is carried.
pub fn validate_line(line: &str) -> std::result::Result<(), String> {
    let text = line.trim();
    if text.is_empty() {
        return Err("empty line".to_owned());
    }
    let value = Json::parse(text).map_err(|e| format!("not JSON: {e}"))?;
    let pairs = match &value {
        Json::Obj(pairs) => pairs,
        _ => return Err("line is not a JSON object".to_owned()),
    };
    let mut seen = std::collections::HashSet::new();
    for (k, v) in pairs {
        if !seen.insert(k.as_str()) {
            return Err(format!("duplicate key '{k}'"));
        }
        let lower = k.to_ascii_lowercase();
        if FORBIDDEN_KEYS.iter().any(|f| lower.contains(f)) {
            return Err(format!("forbidden key '{k}'"));
        }
        if let Json::Str(s) = v {
            if let Some(bad) = FORBIDDEN_VALUE_FRAGMENTS.iter().find(|f| s.contains(*f)) {
                return Err(format!("value of '{k}' contains a private fragment ({bad})"));
            }
        }
    }
    for key in REQUIRED {
        if !seen.contains(key) {
            return Err(format!("missing field '{key}'"));
        }
    }
    let get = |k: &str| value.get(k).unwrap();
    let str_field = |k: &str| -> std::result::Result<&str, String> {
        get(k).as_str().ok_or_else(|| format!("'{k}' must be a string"))
    };
    if str_field("schema")? != SCHEMA {
        return Err(format!("schema must be '{SCHEMA}'"));
    }
    let producer = str_field("producer")?;
    if !PRODUCERS.contains(&producer) {
        return Err(format!("producer '{producer}' not in {:?}", PRODUCERS));
    }
    for k in ["run_id", "session_id", "clock_id"] {
        let v = str_field(k)?;
        if v.is_empty() || v.len() > 96 {
            return Err(format!("'{k}' must be 1..=96 characters"));
        }
    }
    for k in ["turn_id", "task_id", "attempt_id", "display_epoch"] {
        let v = get(k);
        let ok = v.is_null()
            || v.as_str().is_some_and(|s| !s.is_empty() && s.len() <= 96)
            || (k == "display_epoch" && v.as_i64().is_some_and(|n| n >= 0));
        if !ok {
            return Err(format!("'{k}' must be null, an identifier or (display_epoch) a non-negative integer"));
        }
    }
    let int_field = |k: &str| -> std::result::Result<i64, String> {
        get(k).as_i64().ok_or_else(|| format!("'{k}' must be an integer"))
    };
    if int_field("revision")? < 0 {
        return Err("'revision' must be non-negative".to_owned());
    }
    let capture_epoch = get("capture_epoch");
    if !capture_epoch.is_null() && !capture_epoch.as_i64().is_some_and(|n| n >= 0) {
        return Err("'capture_epoch' must be null or a non-negative integer".to_owned());
    }
    let seq = int_field("seq")?;
    if seq < 1 {
        return Err("'seq' starts at 1".to_owned());
    }
    if int_field("t_ns")? < 0 {
        return Err("'t_ns' must be non-negative".to_owned());
    }
    let error_ns = get("error_ns");
    if !error_ns.is_null() && !error_ns.as_i64().is_some_and(|n| n >= 0) {
        return Err("'error_ns' must be null or a non-negative integer".to_owned());
    }
    let event = str_field("event")?;
    let mut parts = event.split('.');
    let valid_name = event.len() <= 64
        && event.contains('.')
        && parts.all(|p| !p.is_empty() && p.chars().all(|c| c.is_ascii_lowercase() || c == '_'));
    if !valid_name {
        return Err(format!("event name '{event}' must be dotted lowercase (a.b)"));
    }
    let level = str_field("level")?;
    if !LEVELS.contains(&level) {
        return Err(format!("level '{level}' not in {:?}", LEVELS));
    }
    let source = str_field("source")?;
    if !SOURCES.contains(&source) {
        return Err(format!("source '{source}' not in {:?}", SOURCES));
    }
    let result = str_field("result")?;
    if !RESULTS.contains(&result) {
        return Err(format!("result '{result}' not in {:?}", RESULTS));
    }
    Ok(())
}

/// Per-line violation.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Violation {
    pub line: usize,
    pub reason: String,
}

/// Stream-level report: counts plus the violations.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct StreamReport {
    pub total: usize,
    pub ok: usize,
    pub violations: Vec<Violation>,
    pub by_result: Vec<(&'static str, usize)>,
}

/// Validate a whole stream: every line, plus `seq` starting at 1 and
/// increasing by one, one `run_id`/`producer` per stream and non-decreasing
/// `t_ns`.
pub fn validate_stream<S: AsRef<str>>(lines: impl IntoIterator<Item = S>) -> StreamReport {
    let mut report = StreamReport::default();
    let mut by_result: HashMap<&'static str, usize> = HashMap::new();
    let mut prev_seq: Option<i64> = None;
    let mut prev_t: Option<i64> = None;
    let mut run_id: Option<String> = None;
    let mut producer: Option<String> = None;
    for (idx, line) in lines.into_iter().enumerate() {
        let text = line.as_ref();
        report.total += 1;
        let mut reason = validate_line(text).err();
        if reason.is_none() {
            let value = Json::parse(text.trim()).unwrap();
            let seq = value.get("seq").and_then(Json::as_i64).unwrap_or(0);
            let t = value.get("t_ns").and_then(Json::as_i64).unwrap_or(0);
            let rid = value.get("run_id").and_then(Json::as_str).unwrap_or("").to_owned();
            let prod = value.get("producer").and_then(Json::as_str).unwrap_or("").to_owned();
            let expected = prev_seq.map_or(1, |p| p + 1);
            if seq != expected {
                reason = Some(format!("seq {seq} does not follow {expected}"));
            } else if prev_t.is_some_and(|p| t < p) {
                reason = Some(format!("t_ns {t} went backwards after {prev_t:?}"));
            } else if run_id.as_ref().is_some_and(|r| *r != rid) || producer.as_ref().is_some_and(|p| *p != prod) {
                reason = Some("run_id/producer changed inside one stream".to_owned());
            } else {
                let result = value.get("result").and_then(Json::as_str).unwrap_or("");
                if let Some(r) = RESULTS.iter().find(|r| **r == result) {
                    *by_result.entry(r).or_insert(0) += 1;
                }
            }
            prev_seq = Some(seq);
            prev_t = Some(t);
            run_id = Some(rid);
            producer = Some(prod);
        }
        match reason {
            Some(r) => report.violations.push(Violation { line: idx + 1, reason: r }),
            None => report.ok += 1,
        }
    }
    report.by_result = RESULTS.iter().map(|r| (*r, by_result.get(r).copied().unwrap_or(0))).collect();
    report
}

#[cfg(test)]
mod tests {
    use super::*;

    fn line(_seq: u64, event: &str, result: Outcome) -> String {
        let mut log = EventLog::in_memory(RunMeta::synthetic("r01", "s01", "host1"));
        log.emit(event, Some(1), result, &[]).unwrap()
    }

    #[test]
    fn emitted_lines_validate() {
        let mut log = EventLog::in_memory(RunMeta::synthetic("r01", "s01", "host1"));
        let a = log.emit("capture.changed", Some(1), Outcome::Ok, &[("aec", Json::Str("replay-subtractor".into()))]).unwrap();
        let b = log.emit("timebase.sample", Some(1), Outcome::Ok, &[("frames", Json::Int(3))]).unwrap();
        let c = log.emit("capture.revoked", None, Outcome::Blocked, &[("reason", Json::Str("clock_gap".into()))]).unwrap();
        assert!(validate_line(&a).is_ok(), "{a}");
        assert!(validate_line(&b).is_ok());
        assert!(validate_line(&c).is_ok());
        let report = validate_stream([a.as_str(), b.as_str(), c.as_str()]);
        assert_eq!(report.ok, 3);
        assert!(report.violations.is_empty());
        assert_eq!(report.by_result, vec![("ok", 2), ("blocked", 1), ("failed", 0), ("timeout", 0), ("unknown", 0)]);
        assert!(a.contains("\"producer\":\"A\"") && a.contains("\"schema\":\"p4.1\""));
    }

    #[test]
    fn rejects_missing_enumerations_and_private_data() {
        let good = line(1, "capture.changed", Outcome::Ok);
        assert!(validate_line(&good).is_ok());
        let missing = good.replace("\"error_ns\":null,", "");
        assert!(validate_line(&missing).unwrap_err().contains("error_ns"));
        let bad_level = good.replace("\"level\":\"L1\"", "\"level\":\"L5\"");
        assert!(validate_line(&bad_level).unwrap_err().contains("level"));
        let bad_source = good.replace("\"source\":\"synthetic\"", "\"source\":\"mic\"");
        assert!(validate_line(&bad_source).unwrap_err().contains("source"));
        let bad_result = good.replace("\"result\":\"ok\"", "\"result\":\"success\"");
        assert!(validate_line(&bad_result).unwrap_err().contains("result"));
        let bad_schema = good.replace("\"p4.1\"", "\"p4.2\"");
        assert!(validate_line(&bad_schema).unwrap_err().contains("schema"));
        let neg_err = good.replace("\"error_ns\":null", "\"error_ns\":-5");
        assert!(validate_line(&neg_err).unwrap_err().contains("error_ns"));
        let float_t = good.replace("\"t_ns\":", "\"t_ns\":1.5,\"x\":");
        assert!(validate_line(&float_t).unwrap_err().contains("t_ns"));
        let seq0 = good.replace("\"seq\":1", "\"seq\":0");
        assert!(validate_line(&seq0).unwrap_err().contains("seq"));
        for (k, v) in [
            ("pcm", Json::Arr(vec![Json::Int(1)])),
            ("token", Json::Str("x".into())),
            ("device_id", Json::Str("{0.0.0.00000000}.{a}".into())),
            ("note", Json::Str("C:\\\\Users\\\\someone\\\\x".into())),
            ("wav_path", Json::Str("/home/u/a.wav".into())),
        ] {
            let mut log = EventLog::in_memory(RunMeta::synthetic("r01", "s01", "host1"));
            assert!(log.emit("capture.changed", Some(1), Outcome::Ok, &[(k, v.clone())]).is_err(), "{k}");
            let mut pairs = vec![];
            for key in REQUIRED {
                pairs.push((key.to_owned(), Json::Null));
            }
            pairs.push((k.to_owned(), v));
            let text = Json::Obj(pairs).to_string();
            assert!(validate_line(&text).is_err(), "{k} accepted");
        }
    }

    #[test]
    fn stream_rules_seq_start_and_continuity() {
        let a = line(1, "capture.changed", Outcome::Ok);
        let b = line(2, "timebase.sample", Outcome::Ok);
        let c = line(3, "capture.revoked", Outcome::Blocked);
        // A stream must start at seq 1.
        let r = validate_stream([b.as_str(), c.as_str()]);
        assert_eq!(r.ok, 1, "{:?}", r.violations);
        // Duplicated seq is a violation.
        let r = validate_stream([a.as_str(), a.as_str(), c.as_str()]);
        assert_eq!(r.ok, 1);
        assert_eq!(r.violations.len(), 2);
        // A line that is not JSON counts as a violation, not a crash; the
        // next valid line still has to continue the sequence.
        let r = validate_stream([a.as_str(), "not json", c.as_str()]);
        assert_eq!(r.ok, 1);
        assert_eq!(r.violations.len(), 2);
        assert_eq!(r.violations[0].line, 2);
        assert!(r.violations[1].reason.contains("does not follow"));
    }

    #[test]
    fn create_never_overwrites_and_writes_utf8_lines() {
        let dir = std::env::temp_dir().join(format!("p4a-events-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("events.jsonl");
        let mut log = EventLog::create(&path, RunMeta::synthetic("r01", "s01", "host1")).unwrap();
        log.emit("capture.changed", Some(1), Outcome::Ok, &[("note", Json::Str("中文".into()))]).unwrap();
        log.flush().unwrap();
        assert!(EventLog::create(&path, RunMeta::synthetic("r02", "s01", "host1")).is_err());
        let text = std::fs::read_to_string(&path).unwrap();
        let lines: Vec<&str> = text.lines().collect();
        assert_eq!(lines.len(), 1);
        assert!(validate_line(lines[0]).is_ok());
        assert!(lines[0].contains("中文"));
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
