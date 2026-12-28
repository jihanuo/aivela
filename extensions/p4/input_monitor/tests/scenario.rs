use std::sync::Arc;

use input_monitor::*;

fn meta(run: &str, source: EventSource, level: Level) -> EventMeta {
    EventMeta::new(run, "virtual", level, source)
        .session("s01")
        .capture_epoch(1)
}

#[test]
fn full_takeover_replay_order_is_preserved_and_validated() {
    let queue = Arc::new(InputQueue::new(64));
    let own = Arc::new(OwnDispatchLog::new());
    let sink = HookSink::new(queue.clone(), own.clone(), 1);

    // Agent injects a click (all three signals) and types a key.
    own.record_auto(100, 1_000_000_000, DispatchKind::ButtonDown(Button::Left));
    sink.on_hook(
        1_000_000_200,
        RawKind::ButtonDown {
            button: Button::Left,
            point_px: Some((400, 300)),
        },
        true,
        EVENT_TAG,
    );
    own.record_auto(101, 1_100_000_000, DispatchKind::KeyDown { vk: 0x41 });
    sink.on_hook(1_100_000_200, RawKind::KeyDown { vk: 0x41 }, true, EVENT_TAG);

    // The human clicks and drags: takeover must be visible in order.
    sink.on_hook(2_000_000_000, RawKind::Move { point_px: (500, 500) }, false, 0);
    sink.on_hook(2_010_000_000, RawKind::Move { point_px: (510, 510) }, false, 0);
    sink.on_hook(2_020_000_000, RawKind::ButtonDown { button: Button::Left, point_px: Some((510, 510)) }, false, 0);
    sink.on_hook(2_030_000_000, RawKind::Move { point_px: (520, 520) }, false, 0);
    sink.on_hook(2_040_000_000, RawKind::ButtonUp { button: Button::Left, point_px: Some((520, 520)) }, false, 0);

    // Foreign injection copying the tag without a host record.
    sink.on_hook(3_000_000_000, RawKind::KeyDown { vk: 0x42 }, true, EVENT_TAG);
    // Foreign injection with its own tag.
    sink.on_hook(3_100_000_000, RawKind::KeyDown { vk: 0x43 }, true, 0x7777);
    // Fail-safe hook loss.
    sink.on_hook(4_000_000_000, RawKind::HookLost, false, 0);

    let drained = queue.drain();
    // 9 samples: own click, own key, move+move2 coalesced, button down,
    // move, button up, unknown, foreign, hook lost.
    assert_eq!(drained.len(), 9);
    assert_eq!(drained[2].kind, SampleKind::Move);
    assert_eq!(drained[2].t_ns, 2_000_000_000, "coalesced move keeps first time");
    assert_eq!(drained[2].point_px, Some((510, 510)));

    let mut stream = EventStream::new(meta("replay-1", EventSource::Replay, Level::L1));
    let records: Vec<EventRecord> = drained.iter().map(|s| stream.push_sample(s)).collect();
    let lines: String = records.iter().map(|r| format!("{}\n", r.line)).collect();
    let validated = validate_stream(&lines).unwrap();
    assert_eq!(validated.len(), 9);
    assert_eq!(validated.iter().map(|v| v.seq).collect::<Vec<_>>(), (1..=9).collect::<Vec<_>>());
    assert_eq!(
        validated.iter().map(|v| v.event.as_str()).collect::<Vec<_>>(),
        vec![
            "input.classified", // own click
            "input.classified", // own key
            "input.physical",   // human move
            "input.physical",   // human button down
            "input.physical",   // human move
            "input.physical",   // human button up
            "input.classified", // copied tag -> unknown
            "input.classified", // foreign tag -> blocked
            "input.classified", // hook lost -> failed
        ]
    );
    assert_eq!(validated[0].result, "ok");
    assert_eq!(validated[2].result, "ok");
    assert_eq!(validated[6].result, "unknown");
    assert_eq!(validated[7].result, "blocked");
    assert_eq!(validated[8].result, "failed");
    let physical_count = validated.iter().filter(|v| v.event == "input.physical").count();
    assert_eq!(physical_count, 4);
    // No raw coordinates or typed content anywhere in the stream.
    for r in &records {
        assert!(!r.line.contains("point_px"));
        assert!(!r.line.contains("\"x\":"));
        assert!(!r.line.contains("vk"));
        assert!(!r.line.contains("clipboard"));
    }
}

#[test]
fn display_epoch_change_and_stale_anchor_rejection_in_sequence() {
    let queue = Arc::new(InputQueue::new(32));
    let own = Arc::new(OwnDispatchLog::new());
    let sink = HookSink::new(queue.clone(), own, 1);
    let mut stream = EventStream::new(meta("display-1", EventSource::Replay, Level::L1));

    let store = TopologyStore::new();
    store
        .install(
            1,
            vec![Monitor {
                id: 1,
                rect_px: RectPx::new(0, 0, 1920, 1080),
                work_px: RectPx::new(0, 0, 1920, 1040),
                dpi_x: 96,
                dpi_y: 96,
                rotation: Rotation::Deg0,
            }],
        )
        .unwrap();
    let anchor = (1u32, 1u64); // monitor 1, epoch 1
    assert!(store.is_anchor_valid(anchor.0, anchor.1));

    // Hotplug / zoom change: epoch 2 with 150% DPI and negative-origin monitor.
    let topo2 = Topology::new(
        2,
        vec![
            Monitor {
                id: 1,
                rect_px: RectPx::new(0, 0, 1920, 1080),
                work_px: RectPx::new(0, 0, 1920, 1040),
                dpi_x: 144,
                dpi_y: 144,
                rotation: Rotation::Deg0,
            },
            Monitor {
                id: 2,
                rect_px: RectPx::new(-1920, 0, 0, 1080),
                work_px: RectPx::new(-1920, 0, 0, 1040),
                dpi_x: 144,
                dpi_y: 144,
                rotation: Rotation::Deg270,
            },
        ],
    )
    .unwrap();
    store.install_topology(topo2.clone()).unwrap();
    let _ = sink.on_topology_changed(10_000_000, 2);
    sink.on_hook(11_000_000, RawKind::Move { point_px: (-1, 1) }, false, 0);
    let mut records = Vec::new();
    for s in queue.drain() {
        if s.kind == SampleKind::TopologyChanged {
            records.push(stream.push_display_changed(s.t_ns, &topo2, "topology_changed"));
        } else {
            records.push(stream.push_sample(&s));
        }
    }
    let lines: String = records.iter().map(|r| format!("{}\n", r.line)).collect();
    let validated = validate_stream(&lines).unwrap();
    assert_eq!(validated.len(), 2);
    assert_eq!(validated[0].event, "display.changed");
    assert_eq!(validated[1].event, "input.physical");
    // New epoch works; old anchor is invalid and rejected.
    assert!(!store.is_anchor_valid(anchor.0, anchor.1));
    assert!(store.is_anchor_valid(2, 2));
    let dip = store.to_local_dip((-1, 1), 2, 2).unwrap();
    assert!((dip.x - 1919.0 * 96.0 / 144.0).abs() < 1e-9);
    assert!((dip.y - 1.0 * 96.0 / 144.0).abs() < 1e-9);
    assert!(matches!(
        store.to_local_dip((1, 1), 1, 1),
        Err(GeometryError::EpochMismatch { requested: 1, current: 2 })
    ));
}

#[test]
fn queue_overflow_sequence_surfaces_overflow_and_keeps_critical_events() {
    let queue = Arc::new(InputQueue::new(4));
    let own = Arc::new(OwnDispatchLog::new());
    let sink = HookSink::new(queue.clone(), own, 1);
    // Fill with critical events.
    sink.on_hook(1_000, RawKind::KeyDown { vk: 0x41 }, false, 0);
    sink.on_hook(2_000, RawKind::ButtonDown { button: Button::Right, point_px: Some((1, 1)) }, false, 0);
    sink.on_hook(3_000, RawKind::ButtonUp { button: Button::Right, point_px: Some((1, 1)) }, false, 0);
    sink.on_hook(4_000, RawKind::Wheel { point_px: Some((1, 1)) }, false, 0);
    // A move at saturation is dropped but an Overflow marker is latched.
    let outcome = sink.on_hook(5_000, RawKind::Move { point_px: (9, 9) }, false, 0);
    assert_eq!(outcome, PushOutcome::DroppedMoveOverflow);
    assert!(queue.overflowed());
    let drained = queue.drain();
    assert_eq!(drained.len(), 5);
    assert_eq!(drained.last().unwrap().kind, SampleKind::Overflow);
    // The four critical events survived in order.
    assert_eq!(
        drained[..4].iter().map(|s| s.kind).collect::<Vec<_>>(),
        vec![
            SampleKind::KeyDown,
            SampleKind::ButtonDown,
            SampleKind::ButtonUp,
            SampleKind::Wheel
        ]
    );
    let mut stream = EventStream::new(meta("overflow-1", EventSource::Replay, Level::L1));
    let records: Vec<EventRecord> = drained.iter().map(|s| stream.push_sample(s)).collect();
    let lines: String = records.iter().map(|r| format!("{}\n", r.line)).collect();
    let validated = validate_stream(&lines).unwrap();
    assert_eq!(validated.len(), 5);
    assert_eq!(validated.last().unwrap().result, "failed");
    assert!(records.iter().all(|r| !r.line.contains("\"point_px\"")));
    assert!(!queue.overflowed());
}