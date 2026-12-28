use input_monitor::json::Json;
use input_monitor::*;

fn meta() -> EventMeta {
    EventMeta::new("r01", "host1", Level::L1, EventSource::Synthetic)
        .session("s01")
        .turn("u01")
        .task("t01")
        .attempt("a01")
        .revision(0)
        .capture_epoch(3)
        .error_ns(500_000)
}

fn sample(seq: u64, source: InputSource, kind: SampleKind, epoch: u64) -> InputSample {
    InputSample {
        seq,
        t_ns: 1_200_000_000 + seq * 1_000_000,
        source,
        kind,
        display_epoch: epoch,
        point_px: Some((123, 456)),
        button: Some(Button::Left),
        repeat: false,
        modifiers: Modifiers { ctrl: true, ..Modifiers::default() },
        action_id: None,
    }
}

#[test]
fn event_line_has_exact_eighteen_required_fields_and_validates() {
    let mut stream = EventStream::new(meta());
    let rec = stream.push_sample(&sample(1, InputSource::Physical, SampleKind::Move, 1));
    let parsed = Json::parse(&rec.line).unwrap();
    for key in REQUIRED {
        assert!(parsed.get(key).is_some(), "missing {key}");
    }
    assert_eq!(parsed.get("schema").unwrap().as_str(), Some("p4.1"));
    assert_eq!(parsed.get("producer").unwrap().as_str(), Some("C"));
    assert_eq!(parsed.get("event").unwrap().as_str(), Some("input.physical"));
    assert_eq!(parsed.get("result").unwrap().as_str(), Some("ok"));
    assert_eq!(parsed.get("source").unwrap().as_str(), Some("synthetic"));
    assert_eq!(parsed.get("level").unwrap().as_str(), Some("L1"));
    assert_eq!(parsed.get("seq").unwrap().as_i64(), Some(1));
    assert_eq!(parsed.get("error_ns").unwrap().as_i64(), Some(500_000));
    assert_eq!(parsed.get("capture_epoch").unwrap().as_i64(), Some(3));
    assert_eq!(parsed.get("display_epoch").unwrap().as_i64(), Some(1));
    assert_eq!(parsed.get("session_id").unwrap().as_str(), Some("s01"));
    let v = validate_line(&rec.line).unwrap();
    assert_eq!(v.event, "input.physical");
    assert_eq!(v.seq, 1);
}

#[test]
fn physical_event_contains_no_raw_coordinates_or_key_content() {
    let mut stream = EventStream::new(meta());
    let rec = stream.push_sample(&sample(1, InputSource::Physical, SampleKind::Move, 1));
    assert!(!rec.line.contains("123"));
    assert!(!rec.line.contains("456"));
    assert!(!rec.line.contains("point_px"));
    assert!(!rec.line.contains("\"x\""));
    assert!(!rec.line.contains("\"y\""));
    let parsed = Json::parse(&rec.line).unwrap();
    assert_eq!(parsed.get("category").unwrap().as_str(), Some("physical"));
    assert_eq!(parsed.get("kind").unwrap().as_str(), Some("move"));
    assert_eq!(parsed.get("button").unwrap().as_str(), Some("left"));

    // Key events keep only repeat/modifier bits; no vk identity or characters.
    let mut key = sample(2, InputSource::Physical, SampleKind::KeyDown, 1);
    key.button = None;
    key.point_px = None;
    key.modifiers = Modifiers {
        ctrl: true,
        shift: true,
        ..Modifiers::default()
    };
    let rec = stream.push_sample(&key);
    let parsed = Json::parse(&rec.line).unwrap();
    assert_eq!(parsed.get("repeat").unwrap().as_bool(), Some(false));
    assert_eq!(parsed.get("modifiers").unwrap().as_i64(), Some(5));
    assert!(validate_line(&rec.line).is_ok());
    for forbidden in ["vk", "key", "char", "text", "clipboard", "title"] {
        assert!(!rec.line.contains(&format!("\"{forbidden}\":")), "field {forbidden} leaked");
    }
}

#[test]
fn source_categories_are_separated_and_blocked_conservatively() {
    let mut stream = EventStream::new(meta());
    let own = sample(1, InputSource::OwnInjected, SampleKind::ButtonDown, 1);
    let mut own = own;
    own.action_id = Some(42);
    let r_own = stream.push_sample(&own);
    assert_eq!(validate_line(&r_own.line).unwrap().event, "input.classified");
    let p = Json::parse(&r_own.line).unwrap();
    assert_eq!(p.get("category").unwrap().as_str(), Some("own_injected"));
    assert_eq!(p.get("result").unwrap().as_str(), Some("ok"));
    assert_eq!(p.get("action_id").unwrap().as_i64(), Some(42));

    let r_foreign = stream.push_sample(&sample(2, InputSource::ForeignInjected, SampleKind::ButtonDown, 1));
    let v = validate_line(&r_foreign.line).unwrap();
    assert_eq!(v.event, "input.classified");
    assert_eq!(v.result, "blocked");

    let r_unknown = stream.push_sample(&sample(3, InputSource::Unknown, SampleKind::KeyDown, 1));
    let v = validate_line(&r_unknown.line).unwrap();
    assert_eq!(v.event, "input.classified");
    assert_eq!(v.result, "unknown");

    let r_physical = stream.push_sample(&sample(4, InputSource::Physical, SampleKind::Wheel, 1));
    assert_eq!(validate_line(&r_physical.line).unwrap().event, "input.physical");

    let r_lost = stream.push_sample(&sample(5, InputSource::Unknown, SampleKind::HookLost, 1));
    let p = Json::parse(&r_lost.line).unwrap();
    assert_eq!(p.get("event").unwrap().as_str(), Some("input.classified"));
    assert_eq!(p.get("result").unwrap().as_str(), Some("failed"));
    assert_eq!(p.get("reason").unwrap().as_str(), Some("hook_lost"));

    let r_overflow = stream.push_sample(&sample(6, InputSource::Unknown, SampleKind::Overflow, 1));
    let p = Json::parse(&r_overflow.line).unwrap();
    assert_eq!(p.get("kind").unwrap().as_str(), Some("overflow"));
    assert_eq!(p.get("reason").unwrap().as_str(), Some("queue_overflow"));

    // Own injection and unknown/foreign never appear as input.physical.
    for r in [&r_own, &r_foreign, &r_unknown, &r_lost, &r_overflow] {
        assert!(!r.line.contains("\"input.physical\""));
    }
}

#[test]
fn display_changed_is_anonymous_and_valid() {
    let mut stream = EventStream::new(meta());
    let topo = Topology::new(
        2,
        vec![Monitor {
            id: 1,
            rect_px: RectPx::new(-1920, 0, 0, 1080),
            work_px: RectPx::new(-1920, 0, 0, 1040),
            dpi_x: 144,
            dpi_y: 144,
            rotation: Rotation::Deg90,
        }],
    )
    .unwrap();
    let rec = stream.push_display_changed(7_000_000, &topo, "hotplug");
    let v = validate_line(&rec.line).unwrap();
    assert_eq!(v.event, "display.changed");
    assert_eq!(v.result, "ok");
    let p = Json::parse(&rec.line).unwrap();
    assert_eq!(p.get("display_epoch").unwrap().as_i64(), Some(2));
    assert_eq!(p.get("monitor_count").unwrap().as_i64(), Some(1));
    assert_eq!(p.get("reason").unwrap().as_str(), Some("hotplug"));
    assert!(p.get("topology_digest").unwrap().as_str().unwrap().len() == 16);
    // No raw geometry leaks.
    assert!(!rec.line.contains("-1920"));
    assert!(!rec.line.contains("rect_px"));
    assert!(!rec.line.contains("work_px"));
}

#[test]
fn synthetic_events_cannot_claim_physical_source() {
    // Even if the in-memory sample came from a hardware-shaped fixture, a
    // synthetic stream advertises source=synthetic, never source=physical.
    let mut meta_syn = meta();
    meta_syn.source = EventSource::Synthetic;
    let mut stream = EventStream::new(meta_syn);
    let rec = stream.push_sample(&sample(1, InputSource::Physical, SampleKind::ButtonDown, 1));
    let p = Json::parse(&rec.line).unwrap();
    assert_eq!(p.get("source").unwrap().as_str(), Some("synthetic"));
    assert_eq!(p.get("category").unwrap().as_str(), Some("physical"));
    assert_eq!(p.get("level").unwrap().as_str(), Some("L1"));

    // Only a stream marked physical advertises source=physical.
    let mut meta_live = meta();
    meta_live.source = EventSource::Physical;
    meta_live.level = Level::L2;
    let mut live = EventStream::new(meta_live);
    let rec = live.push_sample(&sample(1, InputSource::Physical, SampleKind::ButtonDown, 1));
    let p = Json::parse(&rec.line).unwrap();
    assert_eq!(p.get("source").unwrap().as_str(), Some("physical"));
    assert_eq!(p.get("level").unwrap().as_str(), Some("L2"));
}

#[test]
fn validate_line_rejects_bad_and_private_lines() {
    let mut stream = EventStream::new(meta());
    let good = stream.push_sample(&sample(1, InputSource::Physical, SampleKind::Move, 1)).line;
    assert!(validate_line(&good).is_ok());

    let replace = |from: &str, to: &str| good.replace(from, to);
    // Schema / producer / enums.
    assert!(validate_line(&replace("\"p4.1\"", "\"p4.0\"")).is_err());
    assert!(validate_line(&replace("\"producer\":\"C\"", "\"producer\":\"Z\"")).is_err());
    assert!(validate_line(&replace("\"result\":\"ok\"", "\"result\":\"success\"")).is_err());
    assert!(validate_line(&replace("\"level\":\"L1\"", "\"level\":\"L9\"")).is_err());
    assert!(validate_line(&replace("\"source\":\"synthetic\"", "\"source\":\"mic\"")).is_err());
    // Numeric rules.
    assert!(validate_line(&replace("\"seq\":1", "\"seq\":0")).is_err());
    assert!(validate_line(&replace("\"t_ns\":1201000000", "\"t_ns\":-1")).is_err());
    assert!(validate_line(&replace("\"error_ns\":500000", "\"error_ns\":-5")).is_err());
    // Missing required field.
    assert!(validate_line(&replace("\"clock_id\":\"host1\",", "")).is_err());
    // Mainline-only events fabricated by C.
    assert!(validate_line(&replace("\"event\":\"input.physical\"", "\"event\":\"local.blocked\"")).is_err());
    assert!(validate_line(&replace("\"event\":\"input.physical\"", "\"event\":\"gateway.blocked\"")).is_err());
    assert!(validate_line(&replace("\"event\":\"input.physical\"", "\"event\":\"resume.checked\"")).is_err());
    // Extra content-bearing fields.
    assert!(validate_line(&format!("{},\"point_px\":[1,2]}}", &good[..good.len() - 1])).is_err());
    assert!(validate_line(&format!("{},\"window_title\":\"Secret\"}}", &good[..good.len() - 1])).is_err());
    assert!(validate_line(&format!("{},\"clipboard\":\"x\"}}", &good[..good.len() - 1])).is_err());
    // Private path fragments in values.
    let pathy = replace("\"r01\"", "\"C:\\\\Users\\\\alice\\\\x\"");
    assert!(validate_line(&pathy).is_err());
    // input.physical result must be ok.
    let mut bad_phys = stream.push_sample(&sample(9, InputSource::Physical, SampleKind::Wheel, 1)).line;
    bad_phys = bad_phys.replace("\"result\":\"ok\"", "\"result\":\"failed\"");
    assert!(validate_line(&bad_phys).is_err());
}

#[test]
fn stream_validation_enforces_contiguous_seq_single_producer_and_run() {
    let mut stream = EventStream::new(meta());
    let recs = vec![
        stream.push_sample(&sample(1, InputSource::Physical, SampleKind::Move, 1)),
        stream.push_sample(&sample(2, InputSource::ForeignInjected, SampleKind::ButtonDown, 1)),
        stream.push_sample(&sample(3, InputSource::Unknown, SampleKind::HookLost, 1)),
        stream.push_sample(&sample(4, InputSource::Physical, SampleKind::KeyUp, 1)),
    ];
    let text: String = recs.iter().map(|r| format!("{}\n", r.line)).collect();
    let parsed = validate_stream(&text).unwrap();
    assert_eq!(parsed.len(), 4);
    assert_eq!(parsed.iter().map(|e| e.seq).collect::<Vec<_>>(), vec![1, 2, 3, 4]);

    // Gap in seq.
    let gapped = format!("{}\n{}\n", recs[0].line, recs[2].line);
    assert!(validate_stream(&gapped).is_err());
    // Duplicate seq/line.
    let dup = format!("{}\n{}\n", recs[0].line, recs[0].line);
    assert!(validate_stream(&dup).is_err());
    // Different run id in the same file.
    let mut other = EventStream::new(
        EventMeta::new("r02", "host1", Level::L1, EventSource::Synthetic),
    );
    let r2 = other.push_sample(&sample(2, InputSource::Physical, SampleKind::KeyUp, 1));
    let mixed = format!("{}\n{}\n", recs[0].line, r2.line);
    assert!(validate_stream(&mixed).is_err());
    // Empty stream rejected.
    assert!(validate_stream("").is_err());
    // Trailing newline is fine.
    assert!(validate_stream(&format!("{}\n\n", recs[0].line)).is_ok());
}