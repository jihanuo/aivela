use std::sync::Arc;

use input_monitor::*;

fn sample(seq: u64, t_ns: u64, source: InputSource, kind: SampleKind, epoch: u64) -> InputSample {
    InputSample {
        seq,
        t_ns,
        source,
        kind,
        display_epoch: epoch,
        point_px: if kind == SampleKind::Move { Some((seq as i32, seq as i32)) } else { None },
        button: None,
        repeat: false,
        modifiers: Modifiers::default(),
        action_id: None,
    }
}

#[test]
fn moves_coalesce_and_keep_first_valid_time_and_latest_point() {
    let q = InputQueue::new(16);
    let mut m1 = sample(1, 100, InputSource::Physical, SampleKind::Move, 1);
    m1.point_px = Some((10, 10));
    let mut m2 = sample(2, 110, InputSource::Physical, SampleKind::Move, 1);
    m2.point_px = Some((20, 20));
    let mut m3 = sample(3, 120, InputSource::Physical, SampleKind::Move, 1);
    m3.point_px = Some((30, 30));
    assert_eq!(q.push(m1), PushOutcome::Queued);
    assert_eq!(q.push(m2), PushOutcome::Merged);
    assert_eq!(q.push(m3), PushOutcome::Merged);
    let stats = q.stats();
    assert_eq!(stats.pending, 1);
    assert_eq!(stats.coalesced_moves, 2);
    assert!(!q.overflowed());
    let out = q.drain();
    assert_eq!(out.len(), 1);
    assert_eq!(out[0].kind, SampleKind::Move);
    assert_eq!(out[0].t_ns, 100, "first valid move timestamp is kept");
    assert_eq!(out[0].seq, 1, "first sequence is kept");
    assert_eq!(out[0].point_px, Some((30, 30)), "latest point wins");
}

#[test]
fn moves_do_not_coalesce_across_source_or_display_epoch() {
    let q = InputQueue::new(16);
    q.push(sample(1, 100, InputSource::Physical, SampleKind::Move, 1));
    q.push(sample(2, 110, InputSource::Physical, SampleKind::Move, 2));
    q.push(sample(3, 120, InputSource::OwnInjected, SampleKind::Move, 2));
    assert_eq!(q.stats().pending, 3);
    assert_eq!(q.drain().len(), 3);
}

#[test]
fn saturation_evicts_move_latches_immediate_overflow_and_keeps_escape() {
    let q = InputQueue::new(4);
    assert_eq!(q.push(sample(1, 100, InputSource::Physical, SampleKind::Move, 1)), PushOutcome::Queued);
    assert_eq!(q.push(sample(2, 200, InputSource::Physical, SampleKind::KeyDown, 1)), PushOutcome::Queued);
    assert_eq!(q.push(sample(3, 300, InputSource::Physical, SampleKind::ButtonDown, 1)), PushOutcome::Queued);
    assert_eq!(q.push(sample(4, 400, InputSource::Physical, SampleKind::Wheel, 1)), PushOutcome::Queued);
    assert_eq!(q.len(), 4);
    assert!(!q.overflowed());

    let esc = sample(5, 500, InputSource::Physical, SampleKind::EscapeDown, 1);
    assert_eq!(q.push(esc), PushOutcome::EvictedMoveOverflow);
    // Independent signal is visible immediately, before any drain.
    assert!(q.overflowed());
    assert_eq!(q.overflow_count(), 1);
    let stats = q.stats();
    assert_eq!(stats.evicted_moves, 1);
    assert_eq!(stats.dropped_critical, 0);

    let out = q.drain();
    let kinds: Vec<SampleKind> = out.iter().map(|s| s.kind).collect();
    assert_eq!(
        kinds,
        vec![
            SampleKind::KeyDown,
            SampleKind::ButtonDown,
            SampleKind::Wheel,
            SampleKind::EscapeDown,
            SampleKind::Overflow
        ],
        "critical order is preserved; Overflow marker immediately follows the trigger"
    );
    assert!(!q.overflowed(), "flag resets after the marker is delivered");
    assert_eq!(q.overflow_count(), 1, "cumulative count stays");
}

#[test]
fn saturated_move_is_dropped_but_signalled_not_silent() {
    let q = InputQueue::new(4);
    for i in 0..4 {
        let kind = match i {
            0 => SampleKind::KeyDown,
            1 => SampleKind::ButtonDown,
            2 => SampleKind::ButtonUp,
            _ => SampleKind::Wheel,
        };
        assert_eq!(q.push(sample(i + 1, 100 + i, InputSource::Physical, kind, 1)), PushOutcome::Queued);
    }
    let mv = sample(10, 500, InputSource::Physical, SampleKind::Move, 1);
    assert_eq!(q.push(mv), PushOutcome::DroppedMoveOverflow);
    assert!(q.overflowed());
    assert_eq!(q.stats().dropped_moves, 1);
    let out = q.drain();
    assert_eq!(out.iter().filter(|s| s.kind == SampleKind::Overflow).count(), 1);
    assert!(out.iter().all(|s| s.kind != SampleKind::Move));
    assert_eq!(out.iter().filter(|s| s.kind != SampleKind::Overflow).count(), 4);
}

#[test]
fn all_critical_overflow_stays_bounded_and_never_silent() {
    let q = InputQueue::new(4);
    assert_eq!(q.hard_limit(), 4 + 8);
    let mut outcomes = Vec::new();
    for i in 0..20u64 {
        let kind = if i % 2 == 0 { SampleKind::KeyDown } else { SampleKind::ButtonUp };
        outcomes.push(q.push(sample(i + 1, 100 + i, InputSource::Physical, kind, 1)));
    }
    assert!(q.overflowed());
    let stats = q.stats();
    assert_eq!(stats.pending, q.hard_limit(), "queue stays at the hard bound");
    let out = q.drain();
    assert_eq!(out.len(), q.hard_limit());
    assert!(out.iter().any(|s| s.kind == SampleKind::Overflow));
    let kept_critical = out.iter().filter(|s| s.kind != SampleKind::Overflow).count();
    assert_eq!(kept_critical, q.hard_limit() - 1);
    assert_eq!(stats.dropped_critical, 20 - kept_critical as u64);
    assert_eq!(
        outcomes.iter().filter(|o| **o == PushOutcome::DroppedCriticalOverflow).count() as u64,
        stats.dropped_critical
    );
    assert!(!q.overflowed());
}

#[test]
fn hook_lost_is_queued_even_when_saturated() {
    let q = InputQueue::new(4);
    for i in 0..4u64 {
        q.push(sample(i + 1, 100 + i, InputSource::Physical, SampleKind::KeyDown, 1));
    }
    let lost = sample(9, 900, InputSource::Unknown, SampleKind::HookLost, 1);
    let outcome = q.push(lost);
    assert!(outcome.overflowed());
    let out = q.drain();
    let pos_lost = out.iter().position(|s| s.kind == SampleKind::HookLost).expect("HookLost not lost");
    let pos_overflow = out.iter().position(|s| s.kind == SampleKind::Overflow).expect("Overflow marker");
    assert!(pos_overflow > pos_lost);
    assert_eq!(out[pos_lost].t_ns, 900);
    assert_eq!(out[pos_lost].source, InputSource::Unknown);
}

#[test]
fn non_monotonic_timestamp_is_clamped_and_flagged_not_hidden() {
    let q = InputQueue::new(8);
    q.push(sample(1, 500, InputSource::Physical, SampleKind::KeyDown, 1));
    let out = q.push(sample(2, 400, InputSource::Physical, SampleKind::EscapeDown, 1));
    assert_eq!(out, PushOutcome::QueuedOverflow);
    assert!(q.overflowed());
    assert_eq!(q.stats().non_monotonic, 1);
    let drained = q.drain();
    assert_eq!(drained[0].t_ns, 500);
    assert_eq!(drained[1].t_ns, 500, "clamped to the last monotonic time");
    assert_eq!(drained[1].kind, SampleKind::EscapeDown);
    assert!(drained.iter().any(|s| s.kind == SampleKind::Overflow));
}

#[test]
fn callback_style_sink_tracks_atomic_state_and_classifies_own_injection() {
    let queue = Arc::new(InputQueue::new(64));
    let own = Arc::new(OwnDispatchLog::new());
    own.record_auto(77, 10_000_000, DispatchKind::ButtonDown(Button::Left));
    let sink = HookSink::new(queue.clone(), own.clone(), 3);

    // Injected with our tag but no matching record -> Unknown, conservatively.
    let o1 = sink.on_hook(9_000_000, RawKind::KeyDown { vk: 0x41 }, true, EVENT_TAG);
    assert_eq!(o1, PushOutcome::Queued);
    // Hardware event -> Physical.
    sink.on_hook(10_000_000, RawKind::KeyDown { vk: 0x41 }, false, 0);
    // Real host dispatch: record + injected + tag + kind -> OwnInjected.
    sink.on_hook(
        10_000_500,
        RawKind::ButtonDown {
            button: Button::Left,
            point_px: Some((5, 6)),
        },
        true,
        EVENT_TAG,
    );
    // Foreign injector.
    sink.on_hook(11_000_000, RawKind::KeyDown { vk: 0x42 }, true, 0x1234);

    assert_eq!(sink.raw_events(), 4);
    assert_eq!(sink.key_events(), 3);
    assert_eq!(sink.mouse_events(), 1);
    assert_eq!(sink.last_event_ns(), 11_000_000);
    assert_eq!(sink.display_epoch(), 3);

    let out = queue.drain();
    assert_eq!(out.len(), 4);
    assert_eq!(out[0].source, InputSource::Unknown);
    assert_eq!(out[1].source, InputSource::Physical);
    assert_eq!(out[2].source, InputSource::OwnInjected);
    assert_eq!(out[2].action_id, Some(77));
    assert_eq!(out[3].source, InputSource::ForeignInjected);
    assert!(out.iter().all(|s| s.display_epoch == 3));
}

#[test]
fn sink_auto_repeat_and_drag_order_replay() {
    let queue = Arc::new(InputQueue::new(64));
    let own = Arc::new(OwnDispatchLog::new());
    let sink = HookSink::new(queue.clone(), own, 1);

    // Esc held: down, repeats, up; then rapid second press.
    sink.on_hook(1_000_000, RawKind::KeyDown { vk: VK_ESCAPE }, false, 0);
    sink.on_hook(1_030_000_000, RawKind::KeyDown { vk: VK_ESCAPE }, false, 0);
    sink.on_hook(1_060_000_000, RawKind::KeyDown { vk: VK_ESCAPE }, false, 0);
    sink.on_hook(1_100_000_000, RawKind::KeyUp { vk: VK_ESCAPE }, false, 0);
    sink.on_hook(1_200_000_000, RawKind::KeyDown { vk: VK_ESCAPE }, false, 0);
    sink.on_hook(1_250_000_000, RawKind::KeyUp { vk: VK_ESCAPE }, false, 0);

    // Drag: move, move, button down, move, move, button up.
    sink.on_hook(2_000_000_000, RawKind::Move { point_px: (1, 1) }, false, 0);
    sink.on_hook(2_010_000_000, RawKind::Move { point_px: (2, 2) }, false, 0);
    sink.on_hook(2_020_000_000, RawKind::ButtonDown { button: Button::Left, point_px: Some((2, 2)) }, false, 0);
    sink.on_hook(2_030_000_000, RawKind::Move { point_px: (3, 3) }, false, 0);
    sink.on_hook(2_040_000_000, RawKind::Move { point_px: (4, 4) }, false, 0);
    sink.on_hook(2_050_000_000, RawKind::ButtonUp { button: Button::Left, point_px: Some((4, 4)) }, false, 0);

    let out = queue.drain();
    let kinds: Vec<SampleKind> = out.iter().map(|s| s.kind).collect();
    assert_eq!(
        kinds,
        vec![
            SampleKind::EscapeDown,
            SampleKind::EscapeDown,
            SampleKind::EscapeDown,
            SampleKind::EscapeUp,
            SampleKind::EscapeDown,
            SampleKind::EscapeUp,
            SampleKind::Move,
            SampleKind::ButtonDown,
            SampleKind::Move,
            SampleKind::ButtonUp
        ],
        "all Esc edges ordered, moves coalesced inside each segment"
    );
    assert!(!out[0].repeat);
    assert!(out[1].repeat);
    assert!(out[2].repeat);
    assert!(!out[4].repeat, "fresh press after release is not a repeat");
    // Esc tracker sees exactly two presses from the replayed samples.
    let mut tracker = EscTracker::new();
    for s in &out {
        tracker.observe(s);
    }
    assert_eq!(tracker.presses(), 2);
    assert_eq!(tracker.repeats(), 2);
    // Coalesced moves keep the first time and latest point.
    assert_eq!(out[6].t_ns, 2_000_000_000);
    assert_eq!(out[6].point_px, Some((2, 2)));
    assert_eq!(out[8].t_ns, 2_030_000_000);
    assert_eq!(out[8].point_px, Some((4, 4)));
    assert_eq!(out[7].button, Some(Button::Left));
    assert_eq!(out[9].button, Some(Button::Left));
}

#[test]
fn topology_change_updates_epoch_and_old_anchors_fail() {
    let queue = Arc::new(InputQueue::new(16));
    let own = Arc::new(OwnDispatchLog::new());
    let sink = HookSink::new(queue.clone(), own.clone(), 1);
    let _ = sink.on_topology_changed(5_000_000, 2);
    sink.on_hook(6_000_000, RawKind::KeyDown { vk: 0x41 }, false, 0);
    assert_eq!(sink.display_epoch(), 2);
    let out = queue.drain();
    assert_eq!(out[0].kind, SampleKind::TopologyChanged);
    assert_eq!(out[0].display_epoch, 2);
    assert_eq!(out[0].source, InputSource::Unknown);
    assert_eq!(out[1].display_epoch, 2, "following samples carry the new epoch");

    let store = TopologyStore::new();
    store
        .install(
            2,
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
    assert!(store.is_anchor_valid(1, 2));
    assert!(!store.is_anchor_valid(1, 1), "old anchor invalidated by topology change");
    assert!(matches!(
        store.to_local_dip((1, 1), 1, 1),
        Err(GeometryError::EpochMismatch { requested: 1, current: 2 })
    ));
}

#[test]
fn closed_queue_rejects_callback_and_sink_hook_lost_sets_flag() {
    let queue = Arc::new(InputQueue::new(8));
    let own = Arc::new(OwnDispatchLog::new());
    let sink = HookSink::new(queue.clone(), own, 1);
    sink.on_hook(1_000, RawKind::HookLost, false, 0);
    assert!(sink.hooks_lost());
    let out = queue.drain();
    assert_eq!(out[0].kind, SampleKind::HookLost);
    queue.close();
    assert_eq!(sink.on_hook(2_000, RawKind::KeyDown { vk: 0x41 }, false, 0), PushOutcome::Closed);
    assert_eq!(queue.push(sample(99, 3_000, InputSource::Physical, SampleKind::KeyUp, 1)), PushOutcome::Closed);
}

#[test]
fn coalesce_keeps_first_time_even_when_queue_tail_is_full() {
    // Capacity 4: a held move burst must not overflow because it coalesces.
    let q = InputQueue::new(4);
    q.push(sample(1, 100, InputSource::Physical, SampleKind::KeyDown, 1));
    q.push(sample(2, 200, InputSource::Physical, SampleKind::KeyDown, 1));
    q.push(sample(3, 300, InputSource::Physical, SampleKind::KeyDown, 1));
    q.push(sample(4, 400, InputSource::Physical, SampleKind::Move, 1));
    for i in 0..50 {
        let out = q.push(sample(10 + i, 500 + i, InputSource::Physical, SampleKind::Move, 1));
        assert_eq!(out, PushOutcome::Merged);
    }
    assert!(!q.overflowed(), "coalescing moves does not saturate");
    assert_eq!(q.len(), 4);
    let out = q.drain();
    assert_eq!(out.len(), 4);
    assert_eq!(out[3].t_ns, 400);
}