//! Diagnostics probe for the P4 group A audio frontend.
//!
//! Default / `--capabilities` only lists static capabilities: no device is
//! opened, no sample is captured, no microphone or speaker is touched.
//!
//!   probe                                  same as --capabilities
//!   probe --capabilities                   static capability list (JSON)
//!   probe --devices                        enumerate endpoints (labels only)
//!   probe --replay <name|file.json>        offline synthetic replay (L1)
//!   probe --replay-all --out <dir>         standard replay suite + artefacts
//!   probe --shared <dir> --replay <...>    write shared/ for group B
//!   probe --fixtures <dir>                 write samples.jsonl / invalid.jsonl
//!   probe --validate <events.jsonl>        validate a P4.1 stream
//!   probe --live --allow-live --seconds N  live capture (explicit, time-limited)
//!
//! `--live` needs the `wasapi` feature and `--allow-live`; it was not run in
//! this round (no microphone/speaker authorisation).

use std::path::{Path, PathBuf};
use std::process::ExitCode;

use audio_frontend::event::{validate_line, validate_stream};
use audio_frontend::json::Json;
use audio_frontend::replay::{self, BufferPattern, Inject, Scenario};
use audio_frontend::{capabilities, EVENTS};
use audio_frontend::{Fault, Revoke};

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
    devices: bool,
    replay: Option<String>,
    replay_all: bool,
    out: Option<PathBuf>,
    shared: Option<PathBuf>,
    fixtures: Option<PathBuf>,
    validate: Option<PathBuf>,
    live: bool,
    allow_live: bool,
    seconds: u64,
    json: bool,
}

fn parse_args(args: &[String]) -> Result<Args, String> {
    let mut a = Args { seconds: 5, ..Args::default() };
    let mut i = 0;
    while i < args.len() {
        let arg = args[i].as_str();
        let next = |i: &mut usize, name: &str| -> Result<String, String> {
            *i += 1;
            args.get(*i).cloned().ok_or_else(|| format!("{name} needs a value"))
        };
        match arg {
            "--capabilities" | "--help" | "-h" => a.capabilities = true,
            "--devices" => a.devices = true,
            "--replay" => a.replay = Some(next(&mut i, "--replay")?),
            "--replay-all" => a.replay_all = true,
            "--out" => a.out = Some(PathBuf::from(next(&mut i, "--out")?)),
            "--shared" => a.shared = Some(PathBuf::from(next(&mut i, "--shared")?)),
            "--fixtures" => a.fixtures = Some(PathBuf::from(next(&mut i, "--fixtures")?)),
            "--validate" => a.validate = Some(PathBuf::from(next(&mut i, "--validate")?)),
            "--live" => a.live = true,
            "--allow-live" => a.allow_live = true,
            "--seconds" => {
                a.seconds = next(&mut i, "--seconds")?.parse().map_err(|_| "--seconds needs an integer".to_owned())?;
            }
            "--json" => a.json = true,
            other => return Err(format!("unknown argument '{other}' (try --help)")),
        }
        i += 1;
    }
    Ok(a)
}

fn run(args: &[String]) -> Result<ExitCode, String> {
    let a = parse_args(args)?;
    if a.live {
        return live(&a);
    }
    if let Some(path) = &a.validate {
        return validate_file(path);
    }
    if let Some(dir) = &a.fixtures {
        return write_fixtures(dir);
    }
    if a.replay_all {
        let out = a.out.clone().unwrap_or_else(|| PathBuf::from("replay-out"));
        return replay_all(&out, a.shared.as_deref());
    }
    if let Some(name) = &a.replay {
        let scenario = load_scenario(name)?;
        let result = replay::run(&scenario);
        if let Some(dir) = &a.out {
            write_replay_artifacts(dir, &scenario, &result)?;
        }
        if let Some(dir) = &a.shared {
            replay::write_shared(dir, &scenario, &result).map_err(|e| format!("shared: {e}"))?;
        }
        println!("{}", report(&scenario, &result));
        return Ok(ExitCode::SUCCESS);
    }
    if a.devices {
        return devices();
    }
    // Default: capabilities only (never touches a device).
    println!("{}", capabilities_json());
    Ok(ExitCode::SUCCESS)
}

fn capabilities_json() -> Json {
    let c = capabilities();
    #[allow(unused_mut)]
    let mut wasapi = vec![
        ("feature", Json::Bool(c.windows_backend)),
        ("real_device_verified", Json::Bool(false)),
    ];
    #[cfg(feature = "wasapi")]
    {
        let w = audio_frontend::device::win::backend_capabilities();
        wasapi.push(("wasapi_loopback_reference", Json::Bool(w.wasapi_loopback_reference)));
        wasapi.push(("endpoint_notifications", Json::Bool(w.endpoint_notifications)));
        wasapi.push(("lock_detection", Json::Bool(w.lock_detection)));
        wasapi.push(("shared_mode", Json::Bool(w.shared_mode)));
        wasapi.push(("exclusive_mode", Json::Bool(w.exclusive_mode)));
        wasapi.push(("note", Json::Str(w.note.to_owned())));
    }
    Json::obj(vec![
        ("probe_version", Json::Str(VERSION.to_owned())),
        ("schema", Json::Str(c.schema.to_owned())),
        ("producer", Json::Str(c.producer.to_owned())),
        ("events", Json::Arr(c.events.iter().map(|e| Json::Str((*e).to_owned())).collect())),
        ("aec_backends", Json::Arr(c.aec_backends.iter().map(|e| Json::Str((*e).to_owned())).collect())),
        ("device_rates_hz", Json::Arr(vec![Json::Int(44_100), Json::Int(48_000), Json::Int(16_000)])),
        ("proc_rates_hz", Json::Arr(c.proc_rates.iter().map(|r| Json::Int(*r as i64)).collect())),
        ("out_rate_hz", Json::Int(c.out_rate as i64)),
        ("frame_samples", Json::Int(c.frame_samples as i64)),
        ("frame_bytes", Json::Int(c.frame_bytes as i64)),
        ("wasapi", Json::obj(wasapi)),
        ("live_requires_authorization", Json::Bool(true)),
        ("live_run_in_this_round", Json::Bool(false)),
        ("provided_events", Json::Arr(EVENTS.iter().map(|e| Json::Str((*e).to_owned())).collect())),
        ("mainline_events", Json::Arr(vec![
            Json::Str("audio.onset".into()),
            Json::Str("speech.end".into()),
            Json::Str("frame.ready".into()),
            Json::Str("frame.sent".into()),
            Json::Str("model.event".into()),
            Json::Str("cursor.presented".into()),
        ])),
        ("device_touched", Json::Bool(false)),
    ])
}

fn devices() -> Result<ExitCode, String> {
    #[cfg(feature = "wasapi")]
    {
        let list = audio_frontend::device::win::enumerate();
        let arr = Json::Arr(
            list.iter()
                .map(|d| {
                    Json::obj(vec![
                        ("label", Json::Str(d.label.clone())),
                        ("kind", Json::Str(d.kind.to_owned())),
                        ("name", Json::Str(d.name.clone())),
                        ("rate", Json::Int(d.rate as i64)),
                        ("channels", Json::Int(d.channels as i64)),
                        ("sample_format", Json::Str(d.sample_format.to_owned())),
                        ("default", Json::Bool(d.default)),
                    ])
                })
                .collect(),
        );
        println!("{}", Json::obj(vec![("devices", arr), ("raw_ids_logged", Json::Bool(false))]));
        Ok(ExitCode::SUCCESS)
    }
    #[cfg(not(feature = "wasapi"))]
    {
        Err("built without the 'wasapi' feature; rebuild with --features wasapi to enumerate devices".into())
    }
}

fn load_scenario(name: &str) -> Result<Scenario, String> {
    match name {
        "default" => Ok(Scenario::default()),
        "double-talk" => Ok(Scenario::double_talk()),
        "late-onset" => Ok(Scenario::late_onset()),
        path => {
            let text = std::fs::read_to_string(path).map_err(|e| format!("scenario '{path}': {e}"))?;
            let v = Json::parse(&text).map_err(|e| format!("scenario '{path}': {e}"))?;
            Scenario::from_json(&v).map_err(|e| format!("scenario '{path}': {e}"))
        }
    }
}

/// Round a dB value to 0.1 dB for the report.
fn db(v: Option<f32>) -> Json {
    v.map_or(Json::Null, |x| Json::Float(((x as f64) * 10.0).round() / 10.0))
}

fn report(s: &Scenario, r: &replay::ReplayResult) -> Json {
    let st = r.stats;
    let refs = st.reference;
    let events_ok = validate_stream(r.events.iter().map(String::as_str));
    Json::obj(vec![
        ("scenario", Json::Str(s.name.clone())),
        ("level", Json::Str("L1".into())),
        ("source", Json::Str("synthetic".into())),
        ("device_in_rate", Json::Int(s.device_in_rate as i64)),
        ("device_out_rate", Json::Int(s.device_out_rate as i64)),
        ("proc_rate", Json::Int(s.proc_rate as i64)),
        ("duration_ms", Json::Int(s.duration_ms as i64)),
        ("buffers", Json::obj(vec![
            ("in_pattern", pattern_json(&s.in_buffers)),
            ("out_pattern", pattern_json(&s.out_buffers)),
            ("in_buffers", Json::Int(r.capture_buffers as i64)),
            ("out_buffers", Json::Int(r.render_buffers as i64)),
        ])),
        ("frames", Json::obj(vec![
            ("emitted", Json::Int(r.frames.len() as i64)),
            ("warmup", Json::Int(st.frames_warmup as i64)),
            ("bytes_each", Json::Int(960)),
            ("first_seq", r.frames.first().map_or(Json::Null, |f| Json::Int(f.seq as i64))),
            ("last_first_sample", r.frames.last().map_or(Json::Null, |f| Json::Int(f.first_sample as i64))),
        ])),
        ("queues", Json::obj(vec![
            ("pending_limit_blocks", Json::Int(8)),
            ("pending_high_water_blocks", Json::Int(st.pending_high_water as i64)),
            ("device_queue_capacity_blocks", Json::Int(64)),
            ("held_blocks", Json::Int(st.held_blocks as i64)),
            ("drops_at_revoke", Json::Int(st.frames_in_flight_at_revoke as i64)),
            ("sink_rejects", Json::Int(st.sink_rejects as i64)),
        ])),
        ("reference_coverage", Json::obj(vec![
            ("windows", Json::Int(refs.windows as i64)),
            ("windows_full", Json::Int(refs.windows_full as i64)),
            ("windows_missing_samples", Json::Int(refs.windows_missing_samples as i64)),
            ("data_blocks", Json::Int(refs.data_blocks as i64)),
            ("silence_blocks", Json::Int(refs.silence_blocks as i64)),
            ("render_gap_fills", Json::Int(st.render_gap_fills as i64)),
        ])),
        ("latency", Json::obj(vec![
            ("basis", Json::Str("emission time minus (frame first-sample time + 20 ms frame length); excludes the 20 ms framing window".into())),
            ("excess_ms_min", Json::Int(r.metrics.delay_ms_min as i64)),
            ("excess_ms_p50", Json::Int(r.metrics.delay_ms_p50 as i64)),
            ("excess_ms_max", Json::Int(r.metrics.delay_ms_max as i64)),
        ])),
        ("canceller", Json::obj(vec![
            ("backend", Json::Str(if s.aec == audio_frontend::AecChoice::Unsupported { "unsupported".into() } else { "replay-subtractor".into() })),
            ("far_only_frames", Json::Int(r.metrics.far_only_frames as i64)),
            ("erle_far_only_db", db(r.metrics.erle_far_only_db)),
            ("near_only_frames", Json::Int(r.metrics.near_only_frames as i64)),
            ("near_preservation_delta_db", db(r.metrics.near_preservation_db)),
            ("double_talk_frames", Json::Int(r.metrics.double_talk_frames as i64)),
            ("double_talk_delta_db", db(r.metrics.double_talk_delta_db)),
            ("onset_leak_frames", Json::Int(r.metrics.onset_leak_frames as i64)),
            ("adapted_blocks", Json::Int(st.aec.adapted_blocks as i64)),
            ("double_talk_blocks", Json::Int(st.aec.double_talk_blocks as i64)),
            ("delay_changes", Json::Int(st.aec.delay_changes as i64)),
            ("mean_erle_cb", Json::Int(st.aec.mean_erle_cb().round() as i64)),
        ])),
        ("revokes", Json::Arr(r.revokes.iter().map(|rv| Json::obj(vec![
            ("reason", Json::Str(rv.reason.code().to_owned())),
            ("detail", Json::Str(rv.reason.detail())),
            ("last_seq", rv.last_seq.map_or(Json::Null, |s| Json::Int(s as i64))),
        ])).collect())),
        ("events", Json::obj(vec![
            ("lines", Json::Int(r.events.len() as i64)),
            ("valid", Json::Int(events_ok.ok as i64)),
            ("violations", Json::Int(events_ok.violations.len() as i64)),
        ])),
    ])
}

fn pattern_json(p: &BufferPattern) -> Json {
    match p {
        BufferPattern::Uniform { ms } => Json::obj(vec![("uniform_ms", Json::Int(*ms as i64))]),
        BufferPattern::Unequal { min_ms, max_ms, seed } => Json::obj(vec![
            ("min_ms", Json::Int(*min_ms as i64)),
            ("max_ms", Json::Int(*max_ms as i64)),
            ("seed", Json::Int(*seed as i64)),
        ]),
    }
}

fn write_replay_artifacts(dir: &Path, s: &Scenario, r: &replay::ReplayResult) -> Result<(), String> {
    std::fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    let report_path = dir.join("report.json");
    std::fs::write(&report_path, report(s, r).to_string() + "\n").map_err(|e| e.to_string())?;
    let events_path = dir.join("events.jsonl");
    std::fs::write(&events_path, r.events.join("\n") + if r.events.is_empty() { "" } else { "\n" }).map_err(|e| e.to_string())?;
    Ok(())
}

// ------------------------------------------------------------- suite

struct SuiteCase {
    name: &'static str,
    scenario: Scenario,
    shared: bool,
}

fn suite() -> Vec<SuiteCase> {
    let mut cases = Vec::new();
    cases.push(SuiteCase { name: "normal_48k", scenario: Scenario::default(), shared: true });
    cases.push(SuiteCase {
        name: "normal_44k_unequal",
        scenario: Scenario {
            device_in_rate: 44_100,
            device_out_rate: 44_100,
            proc_rate: 44_100,
            in_buffers: BufferPattern::Unequal { min_ms: 3, max_ms: 17, seed: 5 },
            out_buffers: BufferPattern::Unequal { min_ms: 2, max_ms: 11, seed: 9 },
            ..Scenario::default()
        },
        shared: false,
    });
    cases.push(SuiteCase {
        name: "wrap_gap_late",
        scenario: Scenario {
            name: "wrap-gap-late".into(),
            first_seq: u32::MAX - 3,
            withhold: vec![10, 11],
            late_frames: vec![(20, 7 * replay::MS)],
            duration_ms: 1_200,
            ..Scenario::default()
        },
        shared: true,
    });
    cases.push(SuiteCase {
        name: "double_talk",
        scenario: Scenario::double_talk(),
        shared: false,
    });
    cases.push(SuiteCase { name: "late_onset", scenario: Scenario::late_onset(), shared: false });
    for (name, inject) in [
        ("revoke_clock_gap", Inject::CaptureGap),
        ("revoke_device_change", Inject::DeviceChange),
        ("revoke_reference_break", Inject::ReferenceBreak),
        ("revoke_overflow", Inject::Overflow),
        ("revoke_in_callback", Inject::RevokeInCallback),
    ] {
        // The reference-break case is also exported to shared/ so group B
        // can cross-check a stream that ends with a revoke (no further frames).
        let shared = matches!(inject, Inject::ReferenceBreak);
        cases.push(SuiteCase { name, scenario: Scenario::default().with_fault(700, inject), shared });
    }
    cases
}

fn replay_all(out: &Path, shared: Option<&Path>) -> Result<ExitCode, String> {
    std::fs::create_dir_all(out).map_err(|e| format!("{}: {e}", out.display()))?;
    let mut summary = Vec::new();
    let mut failed = 0usize;
    for case in suite() {
        let r = replay::run(&case.scenario);
        let case_dir = out.join(case.name);
        write_replay_artifacts(&case_dir, &case.scenario, &r)?;
        if case.shared {
            let shared_dir = shared.map(|s| s.join(case.name)).unwrap_or_else(|| out.join("shared").join(case.name));
            replay::write_shared(&shared_dir, &case.scenario, &r).map_err(|e| format!("shared {}: {e}", shared_dir.display()))?;
        }
        let rep = report(&case.scenario, &r);
        let faults: Vec<&Revoke> = r.revokes.iter().filter(|x| x.reason != Fault::Stopped).collect();
        let ok = if case.name.starts_with("revoke_") {
            faults.len() == 1
        } else {
            faults.is_empty()
        };
        if !ok {
            failed += 1;
        }
        summary.push(Json::obj(vec![
            ("case", Json::Str(case.name.to_owned())),
            ("ok", Json::Bool(ok)),
            ("frames", Json::Int(r.frames.len() as i64)),
            ("faults", Json::Int(faults.len() as i64)),
            ("report", rep),
        ]));
    }
    let all_ok = failed == 0;
    let doc = Json::obj(vec![
        ("suite", Json::Str("audio_frontend L1 replay".into())),
        ("level", Json::Str("L1".into())),
        ("source", Json::Str("synthetic".into())),
        ("passed", Json::Int((summary.len() - failed) as i64)),
        ("failed", Json::Int(failed as i64)),
        ("cases", Json::Arr(summary)),
    ]);
    std::fs::write(out.join("replay-suite.json"), doc.to_string() + "\n").map_err(|e| e.to_string())?;
    println!("{}", doc);
    Ok(if all_ok { ExitCode::SUCCESS } else { ExitCode::from(1) })
}

// ------------------------------------------------------------- validate

fn validate_file(path: &Path) -> Result<ExitCode, String> {
    let text = std::fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let report = validate_stream(text.lines());
    let doc = Json::obj(vec![
        ("file", Json::Str(path.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default())),
        ("lines", Json::Int(report.total as i64)),
        ("valid", Json::Int(report.ok as i64)),
        ("invalid", Json::Int(report.violations.len() as i64)),
        ("by_result", Json::Arr(report.by_result.iter().map(|(k, v)| Json::obj(vec![("result", Json::Str((*k).to_owned())), ("count", Json::Int(*v as i64))])).collect())),
        ("violations", Json::Arr(report.violations.iter().map(|v| Json::obj(vec![("line", Json::Int(v.line as i64)), ("reason", Json::Str(v.reason.clone()))])).collect())),
    ]);
    println!("{}", doc);
    Ok(if report.violations.is_empty() { ExitCode::SUCCESS } else { ExitCode::from(1) })
}

// ------------------------------------------------------------- fixtures

/// Build `samples.jsonl` from real replay events (≥2 ok and ≥2 non-ok) and
/// `invalid.jsonl` from deliberately broken lines, then validate both.
fn write_fixtures(dir: &Path) -> Result<ExitCode, String> {
    std::fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    // Re-key one line into its own run_id with seq 1 (one producer file per
    // sample, so every sample validates as a complete stream).
    let rekey = |line: &str, run_id: &str, seq: u64| -> String {
        let v = Json::parse(line).unwrap();
        let Json::Obj(mut pairs) = v else { unreachable!() };
        for (k, val) in pairs.iter_mut() {
            if k == "run_id" {
                *val = Json::Str(run_id.to_owned());
            }
            if k == "seq" {
                *val = Json::Int(seq as i64);
            }
        }
        Json::Obj(pairs).to_string()
    };
    let mut ok_lines: Vec<String> = Vec::new();
    let mut non_ok_lines: Vec<String> = Vec::new();
    // OK samples: capture.changed and the first timebase.sample of the normal replay.
    let normal = replay::run(&Scenario::default());
    for line in &normal.events {
        if line.contains("\"event\":\"capture.changed\"") || line.contains("\"event\":\"timebase.sample\"") {
            ok_lines.push(line.clone());
        }
        if ok_lines.len() == 2 {
            break;
        }
    }
    // Non-ok samples: revoked events from fault scenarios (failed / blocked / ok-stop).
    for inject in [
        Inject::CaptureGap,
        Inject::ReferenceBreak,
        Inject::Overflow,
        Inject::DeviceChange,
        Inject::RevokeInCallback,
    ] {
        let r = replay::run(&Scenario::default().with_fault(700, inject));
        if let Some(line) = r.events.iter().find(|l| l.contains("\"event\":\"capture.revoked\"")) {
            non_ok_lines.push(line.clone());
        }
    }
    // One producer stream: one run_id, one event file, seq from 1, in
    // timestamp order (each sample keeps its real t_ns; only run_id/seq are
    // re-keyed so the samples form one valid stream).
    let mut ordered: Vec<(i64, String)> = ok_lines
        .iter()
        .chain(non_ok_lines.iter())
        .map(|l| {
            let t = Json::parse(l).ok().and_then(|v| v.get("t_ns").and_then(Json::as_i64)).unwrap_or(0);
            (t, l.clone())
        })
        .collect();
    ordered.sort_by_key(|(t, _)| *t);
    let mut out_samples: Vec<String> = Vec::new();
    for (i, (_, line)) in ordered.iter().enumerate() {
        out_samples.push(rekey(line, "fixture-samples", i as u64 + 1));
    }
    for line in &out_samples {
        validate_line(line).map_err(|e| format!("fixture rejected: {e}: {line}"))?;
    }
    std::fs::write(dir.join("samples.jsonl"), out_samples.join("\n") + "\n").map_err(|e| e.to_string())?;

    // Invalid samples: each must be rejected, with the reason recorded.
    let base = out_samples[0].clone();
    let mut invalid: Vec<(String, String)> = Vec::new();
    let push_invalid = |line: String, expect: &str, sink: &mut Vec<(String, String)>| match validate_line(&line) {
        Ok(()) => panic!("invalid fixture accepted: {line}"),
        Err(reason) => {
            assert!(reason.contains(expect), "unexpected reason '{reason}' for {line}");
            sink.push((line, reason));
        }
    };
    push_invalid(base.replace("\"schema\":\"p4.1\"", "\"schema\":\"p4.0\""), "schema", &mut invalid);
    push_invalid(base.replace("\"producer\":\"A\"", "\"producer\":\"Z\""), "producer", &mut invalid);
    push_invalid(base.replace("\"result\":\"ok\"", "\"result\":\"success\""), "result", &mut invalid);
    push_invalid(base.replace("\"level\":\"L1\"", "\"level\":\"L9\""), "level", &mut invalid);
    push_invalid(base.replace("\"source\":\"synthetic\"", "\"source\":\"mic\""), "source", &mut invalid);
    push_invalid(base.replace("\"seq\":1", "\"seq\":0"), "seq", &mut invalid);
    push_invalid(base.replace("\"error_ns\":null", "\"error_ns\":-1"), "error_ns", &mut invalid);
    push_invalid(base.replace("\"capture_epoch\":1", "\"capture_epoch\":-2"), "capture_epoch", &mut invalid);
    push_invalid(base.replace("\"event\":\"capture.changed\"", "\"event\":\"capture changed\""), "event", &mut invalid);
    push_invalid(base.replace(",\"error_ns\":null", ""), "error_ns", &mut invalid);
    push_invalid(
        base.replace("\"aec\":\"replay-subtractor\"", "\"aec\":\"replay-subtractor\",\"pcm\":[1,2]"),
        "pcm",
        &mut invalid,
    );
    push_invalid(
        base.replace("\"aec\":\"replay-subtractor\"", "\"aec\":\"replay-subtractor\",\"device_id\":\"{0.0.0.00000000}.{x}\""),
        "device_id",
        &mut invalid,
    );
    let mut with_path = Json::parse(&base).unwrap();
    if let Json::Obj(pairs) = &mut with_path {
        pairs.push(("note".to_owned(), Json::Str(r"C:\Users\me\x".to_owned())));
    }
    push_invalid(with_path.to_string(), "private", &mut invalid);
    let mut inv = String::new();
    for (i, (line, reason)) in invalid.iter().enumerate() {
        let doc = Json::obj(vec![
            ("line_no", Json::Int((i + 1) as i64)),
            ("line", Json::Str(line.clone())),
            ("expected", Json::Str("rejected".into())),
            ("reason", Json::Str(reason.clone())),
        ]);
        inv.push_str(&doc.to_string());
        inv.push('\n');
    }
    std::fs::write(dir.join("invalid.jsonl"), inv).map_err(|e| e.to_string())?;

    let report = validate_stream(out_samples.iter().map(String::as_str));
    let ok_count = report.by_result.iter().find(|(k, _)| *k == "ok").map(|(_, v)| *v).unwrap_or(0);
    let non_ok: usize = report.by_result.iter().filter(|(k, _)| *k != "ok").map(|(_, v)| *v).sum();
    let doc = Json::obj(vec![
        ("samples", Json::Int(out_samples.len() as i64)),
        ("ok", Json::Int(ok_count as i64)),
        ("non_ok", Json::Int(non_ok as i64)),
        ("invalid", Json::Int(invalid.len() as i64)),
        ("invalid_all_rejected", Json::Bool(true)),
    ]);
    println!("{}", doc);
    Ok(if ok_count >= 2 && non_ok >= 2 && invalid.len() >= 10 { ExitCode::SUCCESS } else { ExitCode::from(1) })
}

// ------------------------------------------------------------- live

fn live(a: &Args) -> Result<ExitCode, String> {
    if !a.allow_live {
        return Err("--live requires --allow-live and a recording authorisation; this round has none".into());
    }
    if a.seconds == 0 || a.seconds > 600 {
        return Err("--seconds must be 1..=600 (time-limited)".into());
    }
    #[cfg(not(feature = "wasapi"))]
    {
        let _ = a;
        Err("Unsupported: built without the 'wasapi' feature".into())
    }
    #[cfg(feature = "wasapi")]
    {
        use audio_frontend::device::win::Backend;
        use audio_frontend::device::SessionGuard;
        use audio_frontend::{Frame, Sink};
        use audio_frontend::{Config, GapPolicy};
        use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
        use std::sync::Arc;
        struct LiveGuard {
            id: String,
            ok: Arc<AtomicBool>,
        }
        impl SessionGuard for LiveGuard {
            fn session_id(&self) -> &str {
                &self.id
            }
            fn authorized(&self) -> bool {
                self.ok.load(Ordering::Acquire)
            }
        }
        struct CountSink {
            frames: Arc<AtomicU64>,
            revokes: Arc<AtomicU64>,
        }
        impl Sink for CountSink {
            fn frame(&mut self, frame: Frame) -> Result<(), Fault> {
                if frame.pcm.len() != 480 {
                    return Err(Fault::Invalid("frame length".into()));
                }
                self.frames.fetch_add(1, Ordering::Relaxed);
                Ok(())
            }
            fn revoke(&mut self, _revoke: Revoke) {
                self.revokes.fetch_add(1, Ordering::Relaxed);
            }
        }
        let ok = Arc::new(AtomicBool::new(true));
        let guard = LiveGuard { id: "live-probe".into(), ok: ok.clone() };
        let frames = Arc::new(AtomicU64::new(0));
        let revokes = Arc::new(AtomicU64::new(0));
        let sink = CountSink { frames: frames.clone(), revokes: revokes.clone() };
        // Loopback of the shared render device is a silent device while idle:
        // fill holes with known silence only for this explicitly authorised run.
        let mut backend = Backend::open(Config::default(), Box::new(sink), Box::new(guard), GapPolicy::FillSilence)
            .map_err(|e| format!("open failed: {e}"))?;
        let nonce: Vec<u8> = (0..32).map(|i| (i as u8).wrapping_mul(37).wrapping_add(11)).collect();
        let key = backend.start(&nonce, 1).map_err(|e| format!("start failed: {e}"))?;
        println!("{}", Json::obj(vec![
            ("live", Json::Bool(true)),
            ("seconds", Json::Int(a.seconds as i64)),
            ("key_prefix", Json::Str(key.prefix())),
            ("status", Json::Str(format!("{:?}", backend.status()))),
        ]));
        let until = std::time::Instant::now() + std::time::Duration::from_secs(a.seconds);
        while std::time::Instant::now() < until {
            std::thread::sleep(std::time::Duration::from_millis(100));
        }
        ok.store(false, Ordering::Release);
        backend.stop().map_err(|e| format!("stop failed: {e}"))?;
        println!("{}", Json::obj(vec![
            ("frames", Json::Int(frames.load(Ordering::Relaxed) as i64)),
            ("revokes", Json::Int(revokes.load(Ordering::Relaxed) as i64)),
            ("stats", Json::Str(format!("{:?}", backend.stats()))),
            ("status", Json::Str(format!("{:?}", backend.status()))),
        ]));
        Ok(ExitCode::SUCCESS)
    }
}
