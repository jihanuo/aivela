//! Diagnostics probe for the P4 group C input monitor.
//!
//! Offline by default: replay scenarios, validate P4.1 streams and write the
//! sanitised fixtures. Nothing here installs a hook or touches a device unless
//! `--live --allow-live --seconds N` is given explicitly.
//!
//!   probe --capabilities                     static capability list (JSON)
//!   probe --validate <events.jsonl>          validate a P4.1 C stream
//!   probe --fixtures <dir>                   write samples.jsonl, invalid.jsonl,
//!                                            scenarios/*.jsonl
//!   probe --replay <scenario.jsonl>          replay a scenario (default offline)
//!   probe --replay-all --out <dir>           run built-in scenarios + artefacts
//!   probe --geometry-check                   synthetic DPI/topology roundtrip suite
//!   probe --topology                         read-only display topology summary
//!   probe --live --allow-live --seconds N    live probe (explicit, time-limited)
//!
//! `--live` was NOT run in this round (no authorisation for global hooks).

use std::fs;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::Arc;

use input_monitor::json::Json;
use input_monitor::*;

const VERSION: &str = env!("CARGO_PKG_VERSION");

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match run(&args) {
        Ok(code) => code,
        Err(msg) => {
            eprintln!("probe: {msg}");
            ExitCode::from(2)
        }
    }
}

#[derive(Default)]
struct Args {
    capabilities: bool,
    replay: Option<String>,
    replay_all: bool,
    out: Option<PathBuf>,
    fixtures: Option<PathBuf>,
    validate: Option<PathBuf>,
    topology: bool,
    geometry_check: bool,
    live: bool,
    allow_live: bool,
    seconds: u64,
    help: bool,
}

fn parse_args(args: &[String]) -> Result<Args, String> {
    let mut a = Args {
        seconds: 5,
        ..Args::default()
    };
    let mut i = 0;
    while i < args.len() {
        let arg = args[i].as_str();
        let next = |i: &mut usize, name: &str| -> Result<String, String> {
            *i += 1;
            args.get(*i).cloned().ok_or_else(|| format!("{name} needs a value"))
        };
        match arg {
            "--capabilities" => a.capabilities = true,
            "--replay" => a.replay = Some(next(&mut i, "--replay")?),
            "--replay-all" => a.replay_all = true,
            "--out" => a.out = Some(PathBuf::from(next(&mut i, "--out")?)),
            "--fixtures" => a.fixtures = Some(PathBuf::from(next(&mut i, "--fixtures")?)),
            "--validate" => a.validate = Some(PathBuf::from(next(&mut i, "--validate")?)),
            "--topology" => a.topology = true,
            "--geometry-check" => a.geometry_check = true,
            "--live" => a.live = true,
            "--allow-live" => a.allow_live = true,
            "--seconds" => {
                a.seconds = next(&mut i, "--seconds")?
                    .parse()
                    .map_err(|_| "--seconds needs an integer".to_owned())?;
            }
            "--help" | "-h" => a.help = true,
            other => return Err(format!("unknown argument {other}")),
        }
        i += 1;
    }
    Ok(a)
}

fn run(args: &[String]) -> Result<ExitCode, String> {
    let a = parse_args(args)?;
    if a.help || (args.is_empty() && !a.replay_all && a.replay.is_none()) {
        print_help();
        return Ok(ExitCode::SUCCESS);
    }
    if a.live {
        return run_live_mode(a.allow_live, a.seconds);
    }
    if a.topology {
        return run_topology_mode();
    }
    if a.geometry_check {
        return run_geometry_check();
    }
    if let Some(dir) = a.fixtures {
        return write_fixtures(&dir).map(|_| ExitCode::SUCCESS);
    }
    if let Some(file) = a.validate {
        let text = fs::read_to_string(&file).map_err(|e| format!("cannot read {}: {e}", file.display()))?;
        match validate_stream(&text) {
            Ok(events) => {
                let mut ok = 0u64;
                let mut blocked = 0u64;
                let mut failed = 0u64;
                let mut unknown = 0u64;
                let mut physical = 0u64;
                let mut display = 0u64;
                for e in &events {
                    match e.result.as_str() {
                        "ok" => ok += 1,
                        "blocked" => blocked += 1,
                        "failed" => failed += 1,
                        "unknown" => unknown += 1,
                        _ => {}
                    }
                    if e.event == "input.physical" {
                        physical += 1;
                    }
                    if e.event == "display.changed" {
                        display += 1;
                    }
                }
                let out = Json::obj(vec![
                    ("valid", Json::Bool(true)),
                    ("lines", Json::Int(events.len() as i64)),
                    ("ok", Json::Int(ok as i64)),
                    ("blocked", Json::Int(blocked as i64)),
                    ("failed", Json::Int(failed as i64)),
                    ("unknown", Json::Int(unknown as i64)),
                    ("input_physical", Json::Int(physical as i64)),
                    ("display_changed", Json::Int(display as i64)),
                ]);
                println!("{}", out.to_string());
                return Ok(ExitCode::SUCCESS);
            }
            Err(e) => {
                let out = Json::obj(vec![("valid", Json::Bool(false)), ("reason", Json::Str(e))]);
                println!("{}", out.to_string());
                return Ok(ExitCode::from(1));
            }
        }
    }
    if a.replay_all {
        let out = a.out.ok_or("--replay-all needs --out <dir>")?;
        return replay_all(&out);
    }
    if let Some(file) = a.replay {
        return replay_file(Path::new(&file));
    }
    if a.capabilities {
        print_capabilities();
        return Ok(ExitCode::SUCCESS);
    }
    print_help();
    Ok(ExitCode::SUCCESS)
}

fn print_help() {
    println!("probe {VERSION} (P4 producer C, schema {SCHEMA})");
    println!("offline default: replay / validate / fixtures / geometry-check / topology");
    println!("  --capabilities");
    println!("  --validate <events.jsonl>");
    println!("  --fixtures <dir>");
    println!("  --replay <scenario.jsonl>");
    println!("  --replay-all --out <dir>");
    println!("  --geometry-check");
    println!("  --topology");
    println!("  --live --allow-live --seconds N   (explicit, time-limited; NOT run this round)");
}

fn print_capabilities() {
    let out = Json::obj(vec![
        ("schema", Json::Str(SCHEMA.into())),
        ("producer", Json::Str(PRODUCER.into())),
        ("version", Json::Str(VERSION.into())),
        ("events", Json::Arr(EVENTS.iter().map(|e| Json::Str((*e).into())).collect())),
        ("live_feature", Json::Bool(cfg!(feature = "live"))),
        ("hook_installed", Json::Bool(false)),
        ("live_requires", Json::Str("--live --allow-live --seconds N".into())),
        ("categories", Json::Arr(vec![
            Json::Str("physical".into()),
            Json::Str("own_injected".into()),
            Json::Str("foreign_injected".into()),
            Json::Str("unknown".into()),
        ])),
    ]);
    println!("{}", out.to_string());
}

// ------------------------------------------------------------------ scenario replay

struct ReplayState {
    queue: Arc<InputQueue>,
    own: Arc<OwnDispatchLog>,
    sink: HookSink,
    store: TopologyStore,
    stream: EventStream,
    records: Vec<EventRecord>,
    roundtrips_ok: u64,
    roundtrips_err: u64,
    failures: Vec<String>,
}

impl ReplayState {
    fn new(meta: EventMeta, capacity: usize, initial_epoch: u64) -> Self {
        let queue = Arc::new(InputQueue::new(capacity));
        let own = Arc::new(OwnDispatchLog::new());
        let sink = HookSink::new(queue.clone(), own.clone(), initial_epoch);
        ReplayState {
            queue,
            own,
            sink,
            store: TopologyStore::new(),
            stream: EventStream::new(meta),
            records: Vec::new(),
            roundtrips_ok: 0,
            roundtrips_err: 0,
            failures: Vec::new(),
        }
    }

    fn apply(&mut self, obj: &Json) -> Result<(), String> {
        let cmd = obj
            .get("cmd")
            .and_then(|v| v.as_str())
            .ok_or("scenario line needs string cmd")?;
        match cmd {
            "queue" => Ok(()),
            "topology" => {
                let epoch = req_u64(obj, "epoch")?;
                let monitors = parse_monitors(obj.get("monitors").ok_or("topology needs monitors")?)?;
                self.store.install(epoch, monitors).map_err(|e| e.to_string())?;
                self.sink.set_display_epoch(epoch);
                Ok(())
            }
            "topology_changed" => {
                let t_ns = req_u64(obj, "t_ns")?;
                let epoch = req_u64(obj, "epoch")?;
                if let Some(ms) = obj.get("monitors") {
                    let monitors = parse_monitors(ms)?;
                    self.store.install(epoch, monitors).map_err(|e| e.to_string())?;
                }
                self.sink.on_topology_changed(t_ns, epoch);
                Ok(())
            }
            "own" => {
                let action_id = req_u64(obj, "action_id")?;
                let t_ns = req_u64(obj, "t_ns")?;
                let kind = dispatch_kind(obj)?;
                let window_ns = opt_u64(obj, "window_ns").unwrap_or(DEFAULT_OWN_WINDOW_NS);
                self.own.record(OwnDispatch::new(action_id, t_ns, kind).with_window(window_ns));
                Ok(())
            }
            "raw" => {
                let t_ns = req_u64(obj, "t_ns")?;
                let kind = raw_kind(obj)?;
                let injected = obj.get("injected").and_then(|v| v.as_bool()).unwrap_or(false);
                let tag = obj.get("tag").and_then(|v| v.as_i64()).unwrap_or(0);
                self.sink.on_hook(t_ns, kind, injected, tag);
                Ok(())
            }
            "hook_lost" => {
                let t_ns = req_u64(obj, "t_ns")?;
                self.sink.on_hook(t_ns, RawKind::HookLost, false, 0);
                Ok(())
            }
            "roundtrip" => {
                let point = parse_point(obj.get("point_px")).ok_or("roundtrip needs point_px [x,y]")?;
                let monitor_id = req_u64(obj, "monitor_id")? as MonitorId;
                let epoch = req_u64(obj, "epoch")?;
                let expect = obj.get("expect").and_then(|v| v.as_str()).unwrap_or("ok");
                let res = self
                    .store
                    .to_local_dip(point, monitor_id, epoch)
                    .and_then(|dip| self.store.to_desktop_px(dip, monitor_id, epoch));
                match (expect, res) {
                    ("ok", Ok(back)) => {
                        if (back.x - point.0).abs() <= 1 && (back.y - point.1).abs() <= 1 {
                            self.roundtrips_ok += 1;
                            Ok(())
                        } else {
                            self.failures.push(format!(
                                "roundtrip monitor {monitor_id} px {point:?} -> ({},{})",
                                back.x, back.y
                            ));
                            Err("roundtrip error exceeded 1 px".into())
                        }
                    }
                    ("ok", Err(e)) => {
                        self.failures.push(format!("roundtrip monitor {monitor_id} px {point:?}: {e}"));
                        Err(format!("roundtrip failed: {e}"))
                    }
                    ("error", Err(_)) => {
                        self.roundtrips_err += 1;
                        Ok(())
                    }
                    ("error", Ok(back)) => {
                        self.failures.push(format!("expected rejection for {point:?}, got ({},{})", back.x, back.y));
                        Err("expected geometry error but conversion succeeded".into())
                    }
                    (other, _) => Err(format!("unknown roundtrip expect '{other}'")),
                }
            }
            other => Err(format!("unknown scenario cmd '{other}'")),
        }
    }

    fn finish(mut self, reason: &str) -> Result<(Vec<EventRecord>, String), String> {
        let drained = self.queue.drain();
        for s in drained {
            let rec = if s.kind == SampleKind::TopologyChanged {
                match self.store.snapshot() {
                    Some(topo) if topo.epoch == s.display_epoch => {
                        self.stream.push_display_changed(s.t_ns, &topo, reason)
                    }
                    _ => self.stream.push_sample(&s),
                }
            } else {
                self.stream.push_sample(&s)
            };
            self.records.push(rec);
        }
        let text: String = self.records.iter().map(|r| format!("{}\n", r.line)).collect();
        if let Err(e) = validate_stream(&text) {
            return Err(format!("emitted stream failed validation: {e}"));
        }
        Ok((self.records, text))
    }
}

fn summary_json(records: &[EventRecord], roundtrip_ok: u64, roundtrip_err: u64) -> Json {
    let mut ok = 0u64;
    let mut blocked = 0u64;
    let mut failed = 0u64;
    let mut unknown = 0u64;
    let mut physical = 0u64;
    let mut classified = 0u64;
    let mut display = 0u64;
    let mut own_injected = 0u64;
    let mut foreign_injected = 0u64;
    let mut overflow = 0u64;
    let mut hook_lost = 0u64;
    for r in records {
        if let Ok(parsed) = Json::parse(&r.line) {
            match parsed.get("result").and_then(|v| v.as_str()) {
                Some("ok") => ok += 1,
                Some("blocked") => blocked += 1,
                Some("failed") => failed += 1,
                Some("unknown") => unknown += 1,
                _ => {}
            }
            match parsed.get("event").and_then(|v| v.as_str()) {
                Some("input.physical") => physical += 1,
                Some("input.classified") => classified += 1,
                Some("display.changed") => display += 1,
                _ => {}
            }
            match parsed.get("category").and_then(|v| v.as_str()) {
                Some("own_injected") => own_injected += 1,
                Some("foreign_injected") => foreign_injected += 1,
                _ => {}
            }
            match parsed.get("kind").and_then(|v| v.as_str()) {
                Some("overflow") => overflow += 1,
                Some("hook_lost") => hook_lost += 1,
                _ => {}
            }
        }
    }
    Json::obj(vec![
        ("ok", Json::Bool(true)),
        ("events", Json::Int(records.len() as i64)),
        ("result_ok", Json::Int(ok as i64)),
        ("result_blocked", Json::Int(blocked as i64)),
        ("result_failed", Json::Int(failed as i64)),
        ("result_unknown", Json::Int(unknown as i64)),
        ("input_physical", Json::Int(physical as i64)),
        ("input_classified", Json::Int(classified as i64)),
        ("display_changed", Json::Int(display as i64)),
        ("own_injected", Json::Int(own_injected as i64)),
        ("foreign_injected", Json::Int(foreign_injected as i64)),
        ("overflow_markers", Json::Int(overflow as i64)),
        ("hook_lost", Json::Int(hook_lost as i64)),
        ("roundtrips_ok", Json::Int(roundtrip_ok as i64)),
        ("roundtrips_error", Json::Int(roundtrip_err as i64)),
    ])
}

fn replay_lines(lines: &[String], source: EventSource, level: Level) -> Result<(Vec<EventRecord>, Json), String> {
    let mut capacity = 4096usize;
    let mut start = 0usize;
    if !lines.is_empty() {
        if let Ok(first) = Json::parse(&lines[0]) {
            if first.get("cmd").and_then(|v| v.as_str()) == Some("queue") {
                capacity = opt_u64(&first, "capacity").unwrap_or(4096) as usize;
                start = 1;
            }
        }
    }
    let meta = EventMeta::new("replay", "virtual", level, source)
        .session("s01")
        .capture_epoch(1);
    let mut state = ReplayState::new(meta, capacity, 1);
    for (idx, line) in lines.iter().enumerate().skip(start) {
        if line.trim().is_empty() {
            continue;
        }
        let obj = Json::parse(line).map_err(|e| format!("line {}: {e}", idx + 1))?;
        state.apply(&obj).map_err(|e| format!("line {}: {e}", idx + 1))?;
    }
    let rt_ok = state.roundtrips_ok;
    let rt_err = state.roundtrips_err;
    let (records, _text) = state.finish("topology_changed")?;
    let summary = summary_json(&records, rt_ok, rt_err);
    Ok((records, summary))
}

fn replay_file(path: &Path) -> Result<ExitCode, String> {
    let text = fs::read_to_string(path).map_err(|e| format!("cannot read {}: {e}", path.display()))?;
    let lines: Vec<String> = text.lines().map(|s| s.to_string()).collect();
    let (records, summary) = replay_lines(&lines, EventSource::Replay, Level::L1)?;
    for r in &records {
        println!("{}", r.line);
    }
    eprintln!("{}", summary.to_string());
    Ok(ExitCode::SUCCESS)
}

fn replay_all(out_dir: &Path) -> Result<ExitCode, String> {
    fs::create_dir_all(out_dir).map_err(|e| format!("create {}: {e}", out_dir.display()))?;
    let scenarios = builtin_scenarios();
    let mut entries = Vec::new();
    let mut all_ok = true;
    for (name, lines) in &scenarios {
        let input_path = out_dir.join(format!("{name}.scenario.jsonl"));
        fs::write(&input_path, lines.join("\n") + "\n")
            .map_err(|e| format!("write {}: {e}", input_path.display()))?;
        match replay_lines(lines, EventSource::Replay, Level::L1) {
            Ok((records, summary)) => {
                let out_path = out_dir.join(format!("{name}.events.jsonl"));
                let text: String = records.iter().map(|r| format!("{}\n", r.line)).collect();
                fs::write(&out_path, text).map_err(|e| format!("write {}: {e}", out_path.display()))?;
                entries.push(Json::obj(vec![
                    ("name", Json::Str((*name).into())),
                    ("ok", Json::Bool(true)),
                    ("scenario", Json::Str(format!("{name}.scenario.jsonl"))),
                    ("events", Json::Str(format!("{name}.events.jsonl"))),
                    ("summary", summary),
                ]));
            }
            Err(e) => {
                all_ok = false;
                entries.push(Json::obj(vec![
                    ("name", Json::Str((*name).into())),
                    ("ok", Json::Bool(false)),
                    ("error", Json::Str(e)),
                ]));
            }
        }
    }
    let manifest = Json::obj(vec![
        ("schema", Json::Str(SCHEMA.into())),
        ("producer", Json::Str(PRODUCER.into())),
        ("level", Json::Str("L1".into())),
        ("all_ok", Json::Bool(all_ok)),
        ("scenarios", Json::Arr(entries)),
    ]);
    fs::write(out_dir.join("manifest.json"), manifest.to_string() + "\n")
        .map_err(|e| format!("write manifest: {e}"))?;
    println!("{}", manifest.to_string());
    Ok(if all_ok { ExitCode::SUCCESS } else { ExitCode::from(1) })
}

// ------------------------------------------------------------------ fixtures

fn write_fixtures(dir: &Path) -> Result<(), String> {
    fs::create_dir_all(dir).map_err(|e| format!("create {}: {e}", dir.display()))?;

    // 1) Valid P4.1 samples: >=2 ok, >=2 non-ok, several source categories.
    let mut stream = EventStream::new(
        EventMeta::new("fixture-samples", "virtual", Level::L1, EventSource::Synthetic)
            .session("s01")
            .capture_epoch(1)
            .error_ns(500_000),
    );
    let mut records = Vec::new();
    let mk = |seq: u64, source: InputSource, kind: SampleKind, button: Option<Button>, repeat: bool, action: Option<u64>| {
        InputSample {
            seq,
            t_ns: 1_200_000_000 + seq * 1_000_000,
            source,
            kind,
            display_epoch: 1,
            point_px: Some((123, 456)),
            button,
            repeat,
            modifiers: Modifiers::default(),
            action_id: action,
        }
    };
    records.push(stream.push_sample(&mk(1, InputSource::Physical, SampleKind::Move, None, false, None)));
    records.push(stream.push_sample(&mk(
        2,
        InputSource::Physical,
        SampleKind::ButtonDown,
        Some(Button::Left),
        false,
        None,
    )));
    records.push(stream.push_sample(&mk(
        3,
        InputSource::OwnInjected,
        SampleKind::ButtonDown,
        Some(Button::Left),
        false,
        Some(42),
    )));
    records.push(stream.push_sample(&mk(4, InputSource::ForeignInjected, SampleKind::KeyDown, None, false, None)));
    records.push(stream.push_sample(&mk(5, InputSource::Unknown, SampleKind::KeyUp, None, false, None)));
    records.push(stream.push_sample(&mk(6, InputSource::Unknown, SampleKind::HookLost, None, false, None)));
    records.push(stream.push_sample(&mk(7, InputSource::Unknown, SampleKind::Overflow, None, false, None)));
    let topo = Topology::new(1, vec![sample_monitor(1, 0, 0, 1920, 1080, 96, Rotation::Deg0)]).unwrap();
    records.push(stream.push_display_changed(1_300_000_000, &topo, "topology_changed"));

    let samples_text: String = records.iter().map(|r| format!("{}\n", r.line)).collect();
    validate_stream(&samples_text).map_err(|e| format!("fixture samples invalid: {e}"))?;
    fs::write(dir.join("samples.jsonl"), &samples_text).map_err(|e| format!("write samples: {e}"))?;

    // 2) Invalid lines with the validator's rejection reason.
    let base = Json::parse(&records[0].line).map_err(|e| e.to_string())?;
    let mutate_line = |f: &dyn Fn(&mut Vec<(String, Json)>) -> Result<(), String>| -> String {
        let mut pairs = vec![];
        if let Json::Obj(ps) = &base {
            pairs = ps.clone();
        }
        let _ = f(&mut pairs);
        Json::Obj(pairs).to_string()
    };
    let set = |pairs: &mut Vec<(String, Json)>, key: &str, val: Json| {
        if let Some(slot) = pairs.iter_mut().find(|(k, _)| k == key) {
            slot.1 = val;
        }
    };
    let mut cases: Vec<(String, String)> = Vec::new();
    cases.push((mutate_line(&|p| { set(p, "schema", Json::Str("p4.0".into())); Ok(()) }), "schema must be p4.1".into()));
    cases.push((mutate_line(&|p| { set(p, "producer", Json::Str("Z".into())); Ok(()) }), "producer must be A-F".into()));
    cases.push((
        mutate_line(&|p| {
            p.retain(|(k, _)| k != "clock_id");
            Ok(())
        }),
        "missing clock_id".into(),
    ));
    cases.push((mutate_line(&|p| { set(p, "result", Json::Str("success".into())); Ok(()) }), "result outside enum".into()));
    cases.push((mutate_line(&|p| { set(p, "level", Json::Str("L9".into())); Ok(()) }), "level outside L1-L4".into()));
    cases.push((mutate_line(&|p| { set(p, "source", Json::Str("mic".into())); Ok(()) }), "source outside enum".into()));
    cases.push((mutate_line(&|p| { set(p, "seq", Json::Int(0)); Ok(()) }), "seq must start at 1".into()));
    cases.push((mutate_line(&|p| { set(p, "t_ns", Json::Int(-1)); Ok(()) }), "t_ns negative".into()));
    cases.push((mutate_line(&|p| { set(p, "error_ns", Json::Int(-5)); Ok(()) }), "error_ns negative".into()));
    cases.push((mutate_line(&|p| { set(p, "event", Json::Str("local.blocked".into())); Ok(()) }), "mainline-only event".into()));
    cases.push((mutate_line(&|p| { set(p, "event", Json::Str("gateway.blocked".into())); Ok(()) }), "mainline-only event".into()));
    cases.push((mutate_line(&|p| { p.push(("point_px".into(), Json::Arr(vec![Json::Int(1), Json::Int(2)]))); Ok(()) }), "raw coordinate field".into()));
    cases.push((mutate_line(&|p| { p.push(("vk".into(), Json::Int(65))); Ok(()) }), "key identity field".into()));
    cases.push((mutate_line(&|p| { p.push(("window_title".into(), Json::Str("Secret".into()))); Ok(()) }), "window title field".into()));
    cases.push((mutate_line(&|p| { p.push(("clipboard".into(), Json::Str("x".into()))); Ok(()) }), "clipboard field".into()));
    cases.push((mutate_line(&|p| { set(p, "run_id", Json::Str("C:\\Users\\alice\\work".into())); Ok(()) }), "private absolute path value".into()));
    cases.push((
        mutate_line(&|p| {
            set(p, "event", Json::Str("input.physical".into()));
            set(p, "result", Json::Str("failed".into()));
            Ok(())
        }),
        "input.physical must have result ok".into(),
    ));
    cases.push(("[]".into(), "line is not an object".into()));
    let mut invalid_text = String::new();
    for (i, (line, expected_reason)) in cases.iter().enumerate() {
        let actual = validate_line(line).err().unwrap_or_else(|| "ACCEPTED (bug)".into());
        let entry = Json::obj(vec![
            ("line_no", Json::Int(i as i64 + 1)),
            ("line", Json::Str(line.clone())),
            ("expected", Json::Str("rejected".into())),
            ("reason", Json::Str(format!("{expected_reason}: {actual}"))),
        ]);
        invalid_text.push_str(&entry.to_string());
        invalid_text.push('\n');
    }
    fs::write(dir.join("invalid.jsonl"), &invalid_text).map_err(|e| format!("write invalid: {e}"))?;

    // 3) Scenario inputs for --replay.
    let scen_dir = dir.join("scenarios");
    fs::create_dir_all(&scen_dir).map_err(|e| format!("create scenarios: {e}"))?;
    for (name, lines) in builtin_scenarios() {
        let p = scen_dir.join(format!("{name}.jsonl"));
        fs::write(&p, lines.join("\n") + "\n").map_err(|e| format!("write {}: {e}", p.display()))?;
    }
    println!(
        "{}",
        Json::obj(vec![
            ("ok", Json::Bool(true)),
            ("samples", Json::Int(records.len() as i64)),
            ("invalid", Json::Int(cases.len() as i64)),
            ("scenarios", Json::Int(builtin_scenarios().len() as i64)),
        ])
        .to_string()
    );
    Ok(())
}

// ------------------------------------------------------------------ built-in scenarios

fn sample_monitor(
    id: MonitorId,
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
    dpi: u32,
    rotation: Rotation,
) -> Monitor {
    Monitor {
        id,
        rect_px: RectPx::new(left, top, right, bottom),
        work_px: RectPx::new(left, top, right, bottom - 40_i32.min(bottom - top)),
        dpi_x: dpi,
        dpi_y: dpi,
        rotation,
    }
}

fn monitor_json(m: &Monitor) -> Json {
    Json::obj(vec![
        ("id", Json::Int(m.id as i64)),
        ("rect_px", Json::Arr(vec![
            Json::Int(m.rect_px.left as i64),
            Json::Int(m.rect_px.top as i64),
            Json::Int(m.rect_px.right as i64),
            Json::Int(m.rect_px.bottom as i64),
        ])),
        ("work_px", Json::Arr(vec![
            Json::Int(m.work_px.left as i64),
            Json::Int(m.work_px.top as i64),
            Json::Int(m.work_px.right as i64),
            Json::Int(m.work_px.bottom as i64),
        ])),
        ("dpi_x", Json::Int(m.dpi_x as i64)),
        ("dpi_y", Json::Int(m.dpi_y as i64)),
        ("rotation", Json::Int(m.rotation.degrees() as i64)),
    ])
}

fn opt_json<T, F: Fn(T) -> Json>(v: Option<T>, f: F) -> Json {
    match v {
        Some(x) => f(x),
        None => Json::Null,
    }
}

fn cmd_queue(capacity: usize) -> String {
    Json::obj(vec![("cmd", Json::Str("queue".into())), ("capacity", Json::Int(capacity as i64))]).to_string()
}

fn cmd_topology(epoch: u64, monitors: &[Monitor]) -> String {
    Json::obj(vec![
        ("cmd", Json::Str("topology".into())),
        ("epoch", Json::Int(epoch as i64)),
        ("monitors", Json::Arr(monitors.iter().map(monitor_json).collect())),
    ])
    .to_string()
}

fn cmd_topology_changed(t_ns: u64, epoch: u64, monitors: Option<&[Monitor]>) -> String {
    let mut pairs = vec![
        ("cmd".to_string(), Json::Str("topology_changed".into())),
        ("t_ns".to_string(), Json::Int(t_ns as i64)),
        ("epoch".to_string(), Json::Int(epoch as i64)),
    ];
    if let Some(ms) = monitors {
        pairs.push(("monitors".to_string(), Json::Arr(ms.iter().map(monitor_json).collect())));
    }
    Json::Obj(pairs).to_string()
}

fn cmd_own(
    action_id: u64,
    t_ns: u64,
    kind: &str,
    button: Option<&str>,
    vk: Option<u32>,
) -> String {
    Json::obj(vec![
        ("cmd", Json::Str("own".into())),
        ("action_id", Json::Int(action_id as i64)),
        ("t_ns", Json::Int(t_ns as i64)),
        ("kind", Json::Str(kind.into())),
        ("button", opt_json(button, |b| Json::Str(b.into()))),
        ("vk", opt_json(vk, |v| Json::Int(v as i64))),
        ("window_ns", Json::Int(DEFAULT_OWN_WINDOW_NS as i64)),
    ])
    .to_string()
}

fn cmd_raw(
    t_ns: u64,
    kind: &str,
    point: Option<(i32, i32)>,
    button: Option<&str>,
    vk: Option<u32>,
    injected: bool,
    tag: i64,
) -> String {
    Json::obj(vec![
        ("cmd", Json::Str("raw".into())),
        ("t_ns", Json::Int(t_ns as i64)),
        ("kind", Json::Str(kind.into())),
        ("point_px", opt_json(point, |(x, y)| Json::Arr(vec![Json::Int(x as i64), Json::Int(y as i64)]))),
        ("button", opt_json(button, |b| Json::Str(b.into()))),
        ("vk", opt_json(vk, |v| Json::Int(v as i64))),
        ("injected", Json::Bool(injected)),
        ("tag", Json::Int(tag)),
    ])
    .to_string()
}

fn cmd_hook_lost(t_ns: u64) -> String {
    Json::obj(vec![("cmd", Json::Str("hook_lost".into())), ("t_ns", Json::Int(t_ns as i64))]).to_string()
}

fn cmd_roundtrip(point: (i32, i32), monitor_id: MonitorId, epoch: u64, ok: bool) -> String {
    Json::obj(vec![
        ("cmd", Json::Str("roundtrip".into())),
        ("point_px", Json::Arr(vec![Json::Int(point.0 as i64), Json::Int(point.1 as i64)])),
        ("monitor_id", Json::Int(monitor_id as i64)),
        ("epoch", Json::Int(epoch as i64)),
        ("expect", Json::Str(if ok { "ok" } else { "error" }.into())),
    ])
    .to_string()
}

fn builtin_scenarios() -> Vec<(&'static str, Vec<String>)> {
    let mut out: Vec<(&'static str, Vec<String>)> = Vec::new();

    // Own injection: all three signals; hardware events stay separate.
    out.push((
        "own_injected",
        vec![
            cmd_own(1, 1_000_000_000, "button_down", Some("left"), None),
            cmd_raw(1_000_000_500, "button_down", Some((400, 300)), Some("left"), None, true, EVENT_TAG),
            cmd_own(2, 1_100_000_000, "key_down", None, Some(65)),
            cmd_raw(1_100_000_500, "key_down", None, None, Some(65), true, EVENT_TAG),
            cmd_raw(1_200_000_000, "key_up", None, None, Some(65), false, 0),
            cmd_raw(1_300_000_000, "button_down", Some((10, 10)), Some("left"), None, false, 0),
        ],
    ));

    // Foreign injection, missing tag, copied tag, and one physical move.
    out.push((
        "foreign_and_unknown",
        vec![
            cmd_raw(1_000_000_000, "button_down", Some((1, 1)), Some("left"), None, true, 0x7777),
            cmd_raw(1_100_000_000, "key_down", None, None, Some(66), true, EVENT_TAG),
            cmd_raw(1_200_000_000, "key_up", None, None, Some(66), true, 0),
            cmd_raw(1_300_000_000, "move", Some((5, 5)), None, None, false, 0),
            // Own dispatch with the tag missing is not claimed as ours.
            cmd_own(9, 5_000_000_000, "button_down", Some("right"), None),
            cmd_raw(5_000_100_000, "button_down", Some((7, 7)), Some("right"), None, true, 0),
        ],
    ));

    // Held Esc repeats are marked; two distinct presses count.
    out.push((
        "hold_and_double_escape",
        vec![
            cmd_raw(1_000_000_000, "key_down", None, None, Some(27), false, 0),
            cmd_raw(1_030_000_000, "key_down", None, None, Some(27), false, 0),
            cmd_raw(1_060_000_000, "key_down", None, None, Some(27), false, 0),
            cmd_raw(1_100_000_000, "key_up", None, None, Some(27), false, 0),
            cmd_raw(1_300_000_000, "key_down", None, None, Some(27), false, 0),
            cmd_raw(1_350_000_000, "key_up", None, None, Some(27), false, 0),
        ],
    ));

    // Own click, then a human drag takeover: order and coalescing.
    out.push((
        "drag_takeover",
        vec![
            cmd_own(1, 500_000_000, "button_down", Some("left"), None),
            cmd_raw(500_000_500, "button_down", Some((10, 10)), Some("left"), None, true, EVENT_TAG),
            cmd_raw(1_000_000_000, "move", Some((100, 100)), None, None, false, 0),
            cmd_raw(1_010_000_000, "move", Some((110, 110)), None, None, false, 0),
            cmd_raw(1_020_000_000, "button_down", Some((110, 110)), Some("left"), None, false, 0),
            cmd_raw(1_030_000_000, "move", Some((120, 120)), None, None, false, 0),
            cmd_raw(1_040_000_000, "move", Some((130, 130)), None, None, false, 0),
            cmd_raw(1_050_000_000, "button_up", Some((130, 130)), Some("left"), None, false, 0),
            cmd_raw(1_100_000_000, "key_down", None, None, Some(65), false, 0),
            cmd_raw(1_150_000_000, "key_up", None, None, Some(65), false, 0),
        ],
    ));

    // Saturation: drop a move, latch Overflow immediately, keep all critical.
    out.push((
        "queue_overflow",
        vec![
            cmd_queue(4),
            cmd_raw(1_000_000_000, "key_down", None, None, Some(65), false, 0),
            cmd_raw(1_100_000_000, "button_down", Some((1, 1)), Some("right"), None, false, 0),
            cmd_raw(1_200_000_000, "button_up", Some((1, 1)), Some("right"), None, false, 0),
            cmd_raw(1_300_000_000, "wheel", Some((1, 1)), None, None, false, 0),
            cmd_raw(1_400_000_000, "move", Some((9, 9)), None, None, false, 0),
            cmd_raw(1_500_000_000, "key_down", None, None, Some(27), false, 0),
            cmd_hook_lost(1_600_000_000),
        ],
    ));

    // Hook thread loss is always visible.
    out.push((
        "hook_lost",
        vec![
            cmd_raw(1_000_000_000, "key_down", None, None, Some(65), false, 0),
            cmd_hook_lost(1_050_000_000),
        ],
    ));

    // Mixed keyboard/mouse with an own injected key in between.
    out.push((
        "mixed_keyboard_mouse",
        vec![
            cmd_raw(1_000_000_000, "move", Some((10, 10)), None, None, false, 0),
            cmd_raw(1_010_000_000, "move", Some((11, 11)), None, None, false, 0),
            cmd_raw(1_020_000_000, "button_down", Some((11, 11)), Some("left"), None, false, 0),
            cmd_raw(1_030_000_000, "move", Some((12, 12)), None, None, false, 0),
            cmd_raw(1_040_000_000, "button_up", Some((12, 12)), Some("left"), None, false, 0),
            cmd_raw(1_050_000_000, "wheel", Some((12, 12)), None, None, false, 0),
            cmd_own(3, 1_100_000_000, "key_down", None, Some(66)),
            cmd_raw(1_100_000_200, "key_down", None, None, Some(66), true, EVENT_TAG),
            cmd_raw(1_200_000_000, "key_down", None, None, Some(65), false, 0),
            cmd_raw(1_250_000_000, "key_up", None, None, Some(65), false, 0),
        ],
    ));

    // Geometry: 100/125% -> 150/200%, negative origin, portrait, gap, stale.
    let topo1 = vec![
        sample_monitor(1, 0, 0, 1920, 1080, 96, Rotation::Deg0),
        sample_monitor(2, 2200, 0, 4120, 1080, 120, Rotation::Deg0),
    ];
    let topo2 = vec![
        sample_monitor(1, 0, 0, 1920, 1080, 144, Rotation::Deg0),
        sample_monitor(2, 2200, 0, 4120, 1080, 192, Rotation::Deg0),
        sample_monitor(3, -1080, 0, 0, 1920, 144, Rotation::Deg270),
    ];
    out.push((
        "geometry_roundtrip",
        vec![
            cmd_topology(1, &topo1),
            cmd_roundtrip((0, 0), 1, 1, true),
            cmd_roundtrip((1919, 1079), 1, 1, true),
            cmd_roundtrip((1920, 0), 1, 1, false),
            cmd_roundtrip((2000, 100), 1, 1, false),
            cmd_roundtrip((2200, 0), 2, 1, true),
            cmd_roundtrip((4119, 1079), 2, 1, true),
            cmd_roundtrip((4120, 0), 2, 1, false),
            cmd_topology_changed(10_000_000, 2, Some(&topo2)),
            cmd_roundtrip((0, 0), 1, 2, true),
            cmd_roundtrip((1919, 1079), 1, 2, true),
            cmd_roundtrip((-1080, 0), 3, 2, true),
            cmd_roundtrip((-1, 1919), 3, 2, true),
            cmd_roundtrip((0, 0), 2, 2, false),
            cmd_roundtrip((0, 0), 1, 1, false), // stale epoch
            cmd_raw(20_000_000, "move", Some((0, 0)), None, None, false, 0),
        ],
    ));

    out
}

// ------------------------------------------------------------------ geometry self-check

fn run_geometry_check() -> Result<ExitCode, String> {
    let mut cases = 0u64;
    let mut failures = Vec::new();
    let mut max_err = 0i64;
    let dpi_set = [96u32, 120, 144, 192];
    for (i, &dpi) in dpi_set.iter().enumerate() {
        let left = if i % 2 == 0 { 0 } else { -1920 };
        let m = sample_monitor(1, left, 0, left + 1920, 1080, dpi, Rotation::Deg0);
        let topo = Topology::new((i + 1) as u64, vec![m]).unwrap();
        for x in (left..left + 1920).step_by(53) {
            for y in (0..1080).step_by(47) {
                let dip = topo.to_local_dip((x, y), 1, topo.epoch).map_err(|e| e.to_string())?;
                let back = topo.to_desktop_px(dip, 1, topo.epoch).map_err(|e| e.to_string())?;
                let ex = (back.x - x).abs() as i64;
                let ey = (back.y - y).abs() as i64;
                max_err = max_err.max(ex).max(ey);
                cases += 1;
                if ex > 1 || ey > 1 {
                    failures.push(format!("dpi {dpi} px ({x},{y}) -> ({},{})", back.x, back.y));
                }
            }
        }
    }
    // Portrait / negative origin / cross-screen anchor / gap / stale epoch.
    let a = sample_monitor(1, 0, 0, 1000, 1000, 96, Rotation::Deg0);
    let b = sample_monitor(2, 1000, 0, 2000, 1000, 144, Rotation::Deg0);
    let portrait = sample_monitor(3, -1080, 0, 0, 1920, 120, Rotation::Deg90);
    let topo = Topology::new(5, vec![a, b, portrait]).unwrap();
    for p in [(0, 0), (999, 999), (1000, 0), (1999, 999), (-1080, 0), (-1, 1919)] {
        let id = topo.monitor_at(p, 5).map_err(|e| e.to_string())?;
        let dip = topo.to_local_dip(p, id, 5).map_err(|e| e.to_string())?;
        let back = topo.to_desktop_px(dip, id, 5).map_err(|e| e.to_string())?;
        max_err = max_err.max((back.x - p.0).abs() as i64).max((back.y - p.1).abs() as i64);
        cases += 1;
        if (back.x - p.0).abs() > 1 || (back.y - p.1).abs() > 1 {
            failures.push(format!("point {p:?} -> ({},{})", back.x, back.y));
        }
    }
    let spanning = RectPx::new(900, 100, 1200, 300);
    cases += 2;
    match topo.select_monitor_for_anchor(spanning, Anchor::TopLeft, 5) {
        Ok(1) => {}
        other => failures.push(format!("anchor top_left expected 1, got {other:?}")),
    }
    match topo.select_monitor_for_anchor(spanning, Anchor::TopRight, 5) {
        Ok(2) => {}
        other => failures.push(format!("anchor top_right expected 2, got {other:?}")),
    }
    // Gap and stale epoch rejections.
    let gap_topo = Topology::new(6, vec![sample_monitor(1, 0, 0, 100, 100, 96, Rotation::Deg0), sample_monitor(2, 200, 0, 300, 100, 96, Rotation::Deg0)]).unwrap();
    cases += 2;
    if gap_topo.monitor_at((150, 50), 6) != Err(GeometryError::OutsideTopology) {
        failures.push("gap was not rejected".into());
    }
    if topo.to_local_dip((10, 10), 1, 4) != Err(GeometryError::EpochMismatch { requested: 4, current: 5 }) {
        failures.push("stale epoch was not rejected".into());
    }
    let out = Json::obj(vec![
        ("ok", Json::Bool(failures.is_empty())),
        ("cases", Json::Int(cases as i64)),
        ("max_error_px", Json::Int(max_err)),
        ("failures", Json::Arr(failures.iter().map(|f| Json::Str(f.clone())).collect())),
    ]);
    println!("{}", out.to_string());
    Ok(if failures.is_empty() { ExitCode::SUCCESS } else { ExitCode::from(1) })
}

// ------------------------------------------------------------------ helpers for parsing

fn req_u64(obj: &Json, key: &str) -> Result<u64, String> {
    obj.get(key)
        .and_then(|v| v.as_u64())
        .ok_or_else(|| format!("missing/invalid integer '{key}'"))
}

fn opt_u64(obj: &Json, key: &str) -> Option<u64> {
    obj.get(key).and_then(|v| v.as_u64())
}

fn parse_point(v: Option<&Json>) -> Option<(i32, i32)> {
    match v? {
        Json::Arr(a) if a.len() == 2 => {
            let x = a[0].as_i64()?;
            let y = a[1].as_i64()?;
            Some((x as i32, y as i32))
        }
        _ => None,
    }
}

fn parse_button(s: &str) -> Result<Button, String> {
    match s {
        "left" => Ok(Button::Left),
        "right" => Ok(Button::Right),
        "middle" => Ok(Button::Middle),
        "x1" => Ok(Button::X1),
        "x2" => Ok(Button::X2),
        other => Err(format!("unknown button '{other}'")),
    }
}

fn parse_rect(v: &Json) -> Result<RectPx, String> {
    match v {
        Json::Arr(a) if a.len() == 4 => {
            let n: Vec<i64> = a.iter().filter_map(|x| x.as_i64()).collect();
            if n.len() != 4 {
                return Err("rect needs 4 integers".into());
            }
            Ok(RectPx::new(n[0] as i32, n[1] as i32, n[2] as i32, n[3] as i32))
        }
        _ => Err("rect must be [left,top,right,bottom]".into()),
    }
}

fn parse_monitors(v: &Json) -> Result<Vec<Monitor>, String> {
    let Json::Arr(items) = v else {
        return Err("monitors must be an array".into());
    };
    let mut out = Vec::new();
    for item in items {
        let id = req_u64(item, "id")? as MonitorId;
        let rect = parse_rect(item.get("rect_px").ok_or("monitor needs rect_px")?)?;
        let work = parse_rect(item.get("work_px").ok_or("monitor needs work_px")?)?;
        let dpi_x = req_u64(item, "dpi_x")? as u32;
        let dpi_y = req_u64(item, "dpi_y")? as u32;
        let rot_deg = opt_u64(item, "rotation").unwrap_or(0) as u32;
        let rotation = Rotation::from_degrees(rot_deg).ok_or(format!("bad rotation {rot_deg}"))?;
        out.push(Monitor {
            id,
            rect_px: rect,
            work_px: work,
            dpi_x,
            dpi_y,
            rotation,
        });
    }
    Ok(out)
}

fn dispatch_kind(obj: &Json) -> Result<DispatchKind, String> {
    let kind = obj.get("kind").and_then(|v| v.as_str()).ok_or("own needs kind")?;
    match kind {
        "move" => Ok(DispatchKind::Move),
        "button_down" => Ok(DispatchKind::ButtonDown(parse_button(
            obj.get("button").and_then(|v| v.as_str()).ok_or("button_down needs button")?,
        )?)),
        "button_up" => Ok(DispatchKind::ButtonUp(parse_button(
            obj.get("button").and_then(|v| v.as_str()).ok_or("button_up needs button")?,
        )?)),
        "wheel" => Ok(DispatchKind::Wheel),
        "key_down" => Ok(DispatchKind::KeyDown {
            vk: req_u64(obj, "vk")? as u32,
        }),
        "key_up" => Ok(DispatchKind::KeyUp {
            vk: req_u64(obj, "vk")? as u32,
        }),
        other => Err(format!("unknown dispatch kind '{other}'")),
    }
}

fn raw_kind(obj: &Json) -> Result<RawKind, String> {
    let kind = obj.get("kind").and_then(|v| v.as_str()).ok_or("raw needs kind")?;
    let point = parse_point(obj.get("point_px"));
    let button = obj.get("button").and_then(|v| v.as_str());
    match kind {
        "move" => Ok(RawKind::Move {
            point_px: point.ok_or("move needs point_px")?,
        }),
        "button_down" => Ok(RawKind::ButtonDown {
            button: parse_button(button.ok_or("button_down needs button")?)?,
            point_px: point,
        }),
        "button_up" => Ok(RawKind::ButtonUp {
            button: parse_button(button.ok_or("button_up needs button")?)?,
            point_px: point,
        }),
        "wheel" => Ok(RawKind::Wheel { point_px: point }),
        "key_down" => Ok(RawKind::KeyDown { vk: req_u64(obj, "vk")? as u32 }),
        "key_up" => Ok(RawKind::KeyUp { vk: req_u64(obj, "vk")? as u32 }),
        other => Err(format!("unknown raw kind '{other}'")),
    }
}

// ------------------------------------------------------------------ topology & live

fn run_topology_mode() -> Result<ExitCode, String> {
    #[cfg(feature = "live")]
    {
        let topo = live::read_topology(1).map_err(|e| format!("topology: {e}"))?;
        let monitors: Vec<Json> = topo
            .monitors
            .iter()
            .map(|m| {
                Json::obj(vec![
                    ("id", Json::Int(m.id as i64)),
                    ("width_px", Json::Int(m.rect_px.width())),
                    ("height_px", Json::Int(m.rect_px.height())),
                    ("dpi_x", Json::Int(m.dpi_x as i64)),
                    ("dpi_y", Json::Int(m.dpi_y as i64)),
                    ("rotation", Json::Int(m.rotation.degrees() as i64)),
                ])
            })
            .collect();
        let out = Json::obj(vec![
            ("schema", Json::Str(SCHEMA.into())),
            ("producer", Json::Str(PRODUCER.into())),
            ("read_only", Json::Bool(true)),
            ("monitor_count", Json::Int(topo.monitors.len() as i64)),
            ("monitors", Json::Arr(monitors)),
            ("digest", Json::Str(format!("{:016x}", topo.digest()))),
        ]);
        println!("{}", out.to_string());
        Ok(ExitCode::SUCCESS)
    }
    #[cfg(not(feature = "live"))]
    {
        eprintln!("probe: --topology requires the 'live' feature (windows crate)");
        Ok(ExitCode::from(2))
    }
}

fn run_live_mode(allow_live: bool, seconds: u64) -> Result<ExitCode, String> {
    if !allow_live {
        eprintln!("probe: --live refused: explicit --allow-live is required (no hooks were installed)");
        return Ok(ExitCode::from(2));
    }
    if seconds == 0 || seconds > 300 {
        eprintln!("probe: --live --seconds must be between 1 and 300");
        return Ok(ExitCode::from(2));
    }
    #[cfg(feature = "live")]
    {
        live::run(seconds)
    }
    #[cfg(not(feature = "live"))]
    {
        eprintln!("probe: built without the 'live' feature; no hooks installed");
        Ok(ExitCode::from(2))
    }
}

#[cfg(feature = "live")]
mod live {
    use super::*;
    use std::sync::OnceLock;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::mpsc;
    use std::time::{Duration, Instant};

    use windows::Win32::Foundation::{HINSTANCE, LPARAM, LRESULT, RECT, WPARAM};
    use windows::Win32::Graphics::Gdi::{
        EnumDisplayMonitors, EnumDisplaySettingsW, GetMonitorInfoW, DEVMODEW, ENUM_CURRENT_SETTINGS, HDC, HMONITOR,
        MONITORINFO, MONITORINFOEXW,
    };
    use windows::core::BOOL;
    use windows::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows::Win32::UI::HiDpi::{GetDpiForMonitor, MDT_EFFECTIVE_DPI};
    use windows::Win32::UI::WindowsAndMessaging::{
        CallNextHookEx, DispatchMessageW, HC_ACTION, KBDLLHOOKSTRUCT, LLKHF_INJECTED, LLMHF_INJECTED, MSG,
        MSLLHOOKSTRUCT, PM_REMOVE, PeekMessageW, SetWindowsHookExW, TranslateMessage,
        UnhookWindowsHookEx, WH_KEYBOARD_LL, WH_MOUSE_LL, WM_KEYDOWN, WM_KEYUP, WM_LBUTTONDOWN, WM_LBUTTONUP,
        WM_MBUTTONDOWN, WM_MBUTTONUP, WM_MOUSEMOVE, WM_MOUSEHWHEEL, WM_MOUSEWHEEL, WM_RBUTTONDOWN, WM_RBUTTONUP,
        WM_SYSKEYDOWN, WM_SYSKEYUP, WM_XBUTTONDOWN, WM_XBUTTONUP,
    };

    static SINK: OnceLock<Arc<HookSink>> = OnceLock::new();
    static CLOCK: OnceLock<MonoClock> = OnceLock::new();

    fn device_id(name: &[u16]) -> u32 {
        let mut h: u32 = 2_166_136_261;
        for w in name {
            if *w == 0 {
                break;
            }
            for b in w.to_le_bytes() {
                h ^= b as u32;
                h = h.wrapping_mul(16_777_619);
            }
        }
        if h == 0 { 1 } else { h }
    }

    unsafe extern "system" fn enum_monitor(
        hmon: HMONITOR,
        _hdc: HDC,
        _rect: *mut RECT,
        lparam: LPARAM,
    ) -> BOOL {
        // SAFETY: lparam is the Vec<Monitor> pointer passed by read_topology.
        let out = unsafe { &mut *(lparam.0 as *mut Vec<Monitor>) };
        let mut mi = MONITORINFOEXW::default();
        mi.monitorInfo.cbSize = std::mem::size_of::<MONITORINFOEXW>() as u32;
        // SAFETY: MONITORINFOEXW starts with MONITORINFO and cbSize is set.
        let ok = unsafe { GetMonitorInfoW(hmon, &mut mi.monitorInfo as *mut MONITORINFO) };
        if ok.as_bool() {
            let mut dx = 96u32;
            let mut dy = 96u32;
            // SAFETY: plain DPI query for an enumerated monitor.
            let _ = unsafe { GetDpiForMonitor(hmon, MDT_EFFECTIVE_DPI, &mut dx, &mut dy) };
            if dx == 0 || dy == 0 {
                dx = 96;
                dy = 96;
            }
            let mut rot = Rotation::Deg0;
            let mut dev = DEVMODEW::default();
            dev.dmSize = std::mem::size_of::<DEVMODEW>() as u16;
            // SAFETY: szDevice is a NUL-terminated display device name.
            let ok2 = unsafe {
                EnumDisplaySettingsW(
                    windows::core::PCWSTR(mi.szDevice.as_ptr()),
                    ENUM_CURRENT_SETTINGS,
                    &mut dev,
                )
            };
            if ok2.as_bool() {
                // SAFETY: union field valid when dmFields has orientation; zeroed default is safe.
                let o = unsafe { dev.Anonymous1.Anonymous2.dmDisplayOrientation.0 };
                rot = match o {
                    1 => Rotation::Deg90,
                    2 => Rotation::Deg180,
                    3 => Rotation::Deg270,
                    _ => Rotation::Deg0,
                };
            }
            let r = mi.monitorInfo.rcMonitor;
            let w = mi.monitorInfo.rcWork;
            let id = device_id(&mi.szDevice);
            out.push(Monitor {
                id,
                rect_px: RectPx::new(r.left, r.top, r.right, r.bottom),
                work_px: RectPx::new(w.left, w.top, w.right, w.bottom),
                dpi_x: dx,
                dpi_y: dy,
                rotation: rot,
            });
        }
        BOOL(1)
    }

    pub fn read_topology(epoch: u64) -> Result<Topology, String> {
        let mut monitors: Vec<Monitor> = Vec::new();
        // SAFETY: enum_monitor appends to monitors for the duration of the call.
        let ok = unsafe {
            EnumDisplayMonitors(
                None,
                None,
                Some(enum_monitor),
                LPARAM(&mut monitors as *mut Vec<Monitor> as isize),
            )
        };
        if !ok.as_bool() && monitors.is_empty() {
            return Err("EnumDisplayMonitors failed".into());
        }
        Topology::new(epoch, monitors).map_err(|e| e.to_string())
    }

    fn mouse_button(wparam: u32, mouse_data: u32) -> Option<(bool, Button)> {
        let down = match wparam {
            WM_LBUTTONDOWN | WM_LBUTTONUP => Some((wparam == WM_LBUTTONDOWN, Button::Left)),
            WM_RBUTTONDOWN | WM_RBUTTONUP => Some((wparam == WM_RBUTTONDOWN, Button::Right)),
            WM_MBUTTONDOWN | WM_MBUTTONUP => Some((wparam == WM_MBUTTONDOWN, Button::Middle)),
            WM_XBUTTONDOWN | WM_XBUTTONUP => {
                let hi = ((mouse_data >> 16) & 0xFFFF) as u16;
                let b = if hi == 2 { Button::X2 } else { Button::X1 };
                Some((wparam == WM_XBUTTONDOWN, b))
            }
            _ => None,
        };
        down
    }

    unsafe extern "system" fn keyboard_hook(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
        if code == HC_ACTION as i32 {
            // SAFETY: for HC_ACTION lparam points to KBDLLHOOKSTRUCT.
            let k = unsafe { &*(lparam.0 as *const KBDLLHOOKSTRUCT) };
            let w = wparam.0 as u32;
            let kind = match w {
                WM_KEYDOWN | WM_SYSKEYDOWN => Some(RawKind::KeyDown { vk: k.vkCode }),
                WM_KEYUP | WM_SYSKEYUP => Some(RawKind::KeyUp { vk: k.vkCode }),
                _ => None,
            };
            if let Some(kind) = kind {
                if let (Some(sink), Some(clock)) = (SINK.get(), CLOCK.get()) {
                    let injected = (k.flags.0 & LLKHF_INJECTED.0) != 0;
                    sink.on_hook(clock.now_ns(), kind, injected, k.dwExtraInfo as i64);
                }
            }
        }
        // SAFETY: never swallow input; always pass the event on.
        unsafe { CallNextHookEx(None, code, wparam, lparam) }
    }

    unsafe extern "system" fn mouse_hook(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
        if code == HC_ACTION as i32 {
            // SAFETY: for HC_ACTION lparam points to MSLLHOOKSTRUCT.
            let m = unsafe { &*(lparam.0 as *const MSLLHOOKSTRUCT) };
            let w = wparam.0 as u32;
            let pt = (m.pt.x, m.pt.y);
            let kind = match w {
                WM_MOUSEMOVE => Some(RawKind::Move { point_px: pt }),
                WM_MOUSEWHEEL | WM_MOUSEHWHEEL => Some(RawKind::Wheel { point_px: Some(pt) }),
                other => mouse_button(other, m.mouseData).map(|(down, b)| {
                    if down {
                        RawKind::ButtonDown {
                            button: b,
                            point_px: Some(pt),
                        }
                    } else {
                        RawKind::ButtonUp {
                            button: b,
                            point_px: Some(pt),
                        }
                    }
                }),
            };
            if let Some(kind) = kind {
                if let (Some(sink), Some(clock)) = (SINK.get(), CLOCK.get()) {
                    let injected = (m.flags & LLMHF_INJECTED) != 0;
                    sink.on_hook(clock.now_ns(), kind, injected, m.dwExtraInfo as i64);
                }
            }
        }
        // SAFETY: never swallow input; always pass the event on.
        unsafe { CallNextHookEx(None, code, wparam, lparam) }
    }

    struct UnhookGuard(Option<windows::Win32::UI::WindowsAndMessaging::HHOOK>, Option<windows::Win32::UI::WindowsAndMessaging::HHOOK>);
    impl Drop for UnhookGuard {
        fn drop(&mut self) {
            // SAFETY: unhooking on the thread that installed the hooks.
            if let Some(h) = self.0.take() {
                let _ = unsafe { UnhookWindowsHookEx(h) };
            }
            if let Some(h) = self.1.take() {
                let _ = unsafe { UnhookWindowsHookEx(h) };
            }
        }
    }

    pub fn run(seconds: u64) -> Result<ExitCode, String> {
        let topo = read_topology(1).map_err(|e| format!("topology: {e}"))?;
        let queue = Arc::new(InputQueue::new(1024));
        let own = Arc::new(OwnDispatchLog::new());
        let sink = Arc::new(HookSink::new(queue.clone(), own, topo.epoch));
        let _ = SINK.set(sink.clone());
        let _ = CLOCK.set(MonoClock::new());
        let clock = CLOCK.get().expect("clock set");
        let store = TopologyStore::new();
        store.install_topology(topo.clone()).map_err(|e| e.to_string())?;
        let mut stream = EventStream::new(
            EventMeta::new("live-probe", "monotonic", Level::L2, EventSource::Physical),
        );

        println!(
            "live: monitoring=starting seconds={seconds} hooks=keyboard+mouse injected=false monitors={}",
            topo.monitors.len()
        );

        let (ready_tx, ready_rx) = mpsc::channel::<Result<(), String>>();
        let stop = Arc::new(AtomicBool::new(false));
        let stop_thread = stop.clone();
        let handle = std::thread::Builder::new()
            .name("p4-input-probe".into())
            .spawn(move || {
                // SAFETY: hooks are installed and removed on this thread, which
                // pumps messages; UnhookGuard removes them even on panic/error.
                unsafe {
                    let module = GetModuleHandleW(None).ok().map(|m| HINSTANCE(m.0));
                    let kb = match SetWindowsHookExW(WH_KEYBOARD_LL, Some(keyboard_hook), module, 0) {
                        Ok(h) => h,
                        Err(e) => {
                            let _ = ready_tx.send(Err(format!("keyboard hook failed: {e}")));
                            return;
                        }
                    };
                    let ms = match SetWindowsHookExW(WH_MOUSE_LL, Some(mouse_hook), module, 0) {
                        Ok(h) => h,
                        Err(e) => {
                            let _ = UnhookWindowsHookEx(kb);
                            let _ = ready_tx.send(Err(format!("mouse hook failed: {e}")));
                            return;
                        }
                    };
                    let _guard = UnhookGuard(Some(kb), Some(ms));
                    let _ = ready_tx.send(Ok(()));
                    let mut msg = MSG::default();
                    while !stop_thread.load(Ordering::SeqCst) {
                        let got = PeekMessageW(&mut msg, None, 0, 0, PM_REMOVE);
                        if got.as_bool() {
                            let _ = TranslateMessage(&msg);
                            DispatchMessageW(&msg);
                        } else {
                            std::thread::sleep(Duration::from_millis(2));
                        }
                    }
                    // _guard drops here, unhooking both.
                }
            })
            .map_err(|e| format!("spawn hook thread: {e}"))?;

        match ready_rx.recv_timeout(Duration::from_secs(5)) {
            Ok(Ok(())) => {}
            Ok(Err(e)) => {
                stop.store(true, Ordering::SeqCst);
                let _ = handle.join();
                eprintln!("live: monitoring=failed error={e} hooks_removed=true");
                return Ok(ExitCode::from(1));
            }
            Err(_) => {
                stop.store(true, Ordering::SeqCst);
                let _ = handle.join();
                eprintln!("live: monitoring=failed error=hook thread did not start hooks_removed=true");
                return Ok(ExitCode::from(1));
            }
        }
        println!("live: monitoring=active hooks=keyboard+mouse (read-only: never swallows, never injects)");

        let deadline = Instant::now() + Duration::from_secs(seconds);
        let mut next_status = Instant::now() + Duration::from_secs(1);
        let mut last_topology = topo.clone();
        let mut next_topology_poll = Instant::now() + Duration::from_millis(500);
        let mut display_epoch = topo.epoch;

        while Instant::now() < deadline {
            if Instant::now() >= next_topology_poll {
                next_topology_poll = Instant::now() + Duration::from_millis(500);
                if let Ok(mut fresh) = read_topology(display_epoch + 1) {
                    if fresh.digest() != last_topology.digest() {
                        display_epoch += 1;
                        fresh.epoch = display_epoch;
                        let _ = store.install_topology(fresh.clone());
                        sink.on_topology_changed(clock.now_ns(), display_epoch);
                        let rec = stream.push_display_changed(clock.now_ns(), &fresh, "hotplug");
                        println!("{}", rec.line);
                        last_topology = fresh;
                    }
                }
            }
            for s in queue.drain() {
                if s.kind == SampleKind::TopologyChanged {
                    if let Some(t) = store.snapshot() {
                        let rec = stream.push_display_changed(s.t_ns, &t, "hotplug");
                        println!("{}", rec.line);
                    }
                } else {
                    let rec = stream.push_sample(&s);
                    println!("{}", rec.line);
                }
            }
            if Instant::now() >= next_status {
                next_status = Instant::now() + Duration::from_secs(1);
                let st = queue.stats();
                println!(
                    "live: monitoring=active elapsed={}s raw={} key={} mouse={} overflow={} overflow_count={} hooks_lost={}",
                    clock.now_ns() / 1_000_000_000,
                    sink.raw_events(),
                    sink.key_events(),
                    sink.mouse_events(),
                    st.overflowed,
                    st.overflow_count,
                    sink.hooks_lost()
                );
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        stop.store(true, Ordering::SeqCst);
        let join_ok = handle.join().is_ok();
        // Drain anything left after the hook thread stopped.
        for s in queue.drain() {
            if s.kind != SampleKind::TopologyChanged {
                println!("{}", stream.push_sample(&s).line);
            }
        }
        println!(
            "live: monitoring=stopped elapsed={}s hooks_removed=true thread_joined={}",
            clock.now_ns() / 1_000_000_000,
            join_ok
        );
        if join_ok {
            Ok(ExitCode::SUCCESS)
        } else {
            eprintln!("live: hook thread panicked; hooks were removed by the guard");
            Ok(ExitCode::from(1))
        }
    }
}