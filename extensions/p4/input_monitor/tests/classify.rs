use input_monitor::*;

fn raw(seq: u64, t_ns: u64, kind: RawKind, injected: bool, tag: i64) -> RawInput {
    RawInput {
        seq,
        t_ns,
        kind,
        injected,
        tag,
        repeat: false,
        modifiers: Modifiers::default(),
        display_epoch: 1,
    }
}

#[test]
fn own_injection_needs_all_three_signals_and_matches_once() {
    let log = OwnDispatchLog::new();
    log.record_auto(7, 1_000_000_000, DispatchKind::ButtonDown(Button::Left));
    let r = raw(
        1,
        1_000_001_000,
        RawKind::ButtonDown {
            button: Button::Left,
            point_px: Some((10, 20)),
        },
        true,
        EVENT_TAG,
    );
    let s = classify(r, &log);
    assert_eq!(s.source, InputSource::OwnInjected);
    assert_eq!(s.action_id, Some(7));
    assert_eq!(s.kind, SampleKind::ButtonDown);
    assert_eq!(s.button, Some(Button::Left));
    assert_eq!(s.point_px, Some((10, 20)));

    // The record is consumed: a second identical injected event is not ours.
    let s2 = classify(r, &log);
    assert_eq!(s2.source, InputSource::Unknown);
    assert_eq!(s2.action_id, None);
    assert_eq!(log.matched(), 1);
}

#[test]
fn foreign_injection_with_other_tag_is_blocked_even_with_pending_record() {
    let log = OwnDispatchLog::new();
    log.record_auto(3, 1_000_000_000, DispatchKind::KeyDown { vk: 0x41 });
    let r = raw(1, 1_000_000_500, RawKind::KeyDown { vk: 0x41 }, true, 0x1234);
    let s = classify(r, &log);
    assert_eq!(s.source, InputSource::ForeignInjected);
    assert_eq!(s.action_id, None);
    // The pending host record was not consumed by the foreign event.
    assert_eq!(log.pending(), 1);
    assert_eq!(log.matched(), 0);
}

#[test]
fn own_sendinput_missing_tag_is_not_claimed_as_ours() {
    let log = OwnDispatchLog::new();
    log.record_auto(4, 5_000_000_000, DispatchKind::KeyDown { vk: 0x41 });
    let r = raw(1, 5_000_100_000, RawKind::KeyDown { vk: 0x41 }, true, 0);
    let s = classify(r, &log);
    assert_eq!(s.source, InputSource::ForeignInjected);
    assert_eq!(s.action_id, None);
    assert_eq!(log.pending(), 1);
}

#[test]
fn copied_tag_without_trusted_record_is_unknown_not_own() {
    let log = OwnDispatchLog::new();
    let r = raw(1, 9_000_000_000, RawKind::KeyDown { vk: 0x41 }, true, EVENT_TAG);
    let s = classify(r, &log);
    assert_eq!(s.source, InputSource::Unknown);
    assert_eq!(s.action_id, None);
}

#[test]
fn time_proximity_or_wrong_action_alone_is_not_own() {
    let log = OwnDispatchLog::new();
    log.record(OwnDispatch::new(9, 1_000_000_000, DispatchKind::ButtonDown(Button::Right)).with_window(10_000_000));

    // Wrong button at the same time: not ours, record stays pending.
    let wrong = raw(
        1,
        1_000_000_100,
        RawKind::ButtonDown {
            button: Button::Left,
            point_px: Some((1, 1)),
        },
        true,
        EVENT_TAG,
    );
    assert_eq!(classify(wrong, &log).source, InputSource::Unknown);
    assert_eq!(log.pending(), 1);

    // Right action but outside the dispatch window: not ours.
    let late = raw(
        2,
        1_000_000_000 + 10_000_001,
        RawKind::ButtonDown {
            button: Button::Right,
            point_px: Some((1, 1)),
        },
        true,
        EVENT_TAG,
    );
    assert_eq!(classify(late, &log).source, InputSource::Unknown);
    assert_eq!(log.pending(), 1);

    // Only time proximity and a non-injected flag is physical hardware, never ours.
    let not_injected = raw(
        3,
        1_000_000_000,
        RawKind::ButtonDown {
            button: Button::Right,
            point_px: Some((1, 1)),
        },
        false,
        EVENT_TAG,
    );
    assert_eq!(classify(not_injected, &log).source, InputSource::Physical);

    // All three, inside window: ours.
    let good = raw(
        4,
        1_000_000_000 + 3_000_000,
        RawKind::ButtonDown {
            button: Button::Right,
            point_px: Some((2, 2)),
        },
        true,
        EVENT_TAG,
    );
    let s = classify(good, &log);
    assert_eq!(s.source, InputSource::OwnInjected);
    assert_eq!(s.action_id, Some(9));
}

#[test]
fn prune_expires_stale_records_without_claiming_events() {
    let log = OwnDispatchLog::new();
    log.record_auto(1, 1_000_000_000, DispatchKind::Move);
    log.prune(1_100_000_000);
    assert_eq!(log.pending(), 0);
    assert_eq!(log.expired(), 1);
    let r = raw(1, 1_000_000_100, RawKind::Move { point_px: (1, 2) }, true, EVENT_TAG);
    assert_eq!(classify(r, &log).source, InputSource::Unknown);
}

#[test]
fn hardware_input_never_consumes_own_dispatch_log() {
    let log = OwnDispatchLog::new();
    log.record_auto(11, 2_000_000_000, DispatchKind::KeyDown { vk: 0x1B });
    let hardware = raw(1, 2_000_000_100, RawKind::KeyDown { vk: 0x1B }, false, 0);
    let s = classify(hardware, &log);
    assert_eq!(s.source, InputSource::Physical);
    assert_eq!(s.kind, SampleKind::EscapeDown);
    assert_eq!(log.pending(), 1);

    let own = raw(2, 2_000_010_000, RawKind::KeyDown { vk: 0x1B }, true, EVENT_TAG);
    let s2 = classify(own, &log);
    assert_eq!(s2.source, InputSource::OwnInjected);
    assert_eq!(s2.kind, SampleKind::EscapeDown);
    assert_eq!(s2.action_id, Some(11));
}

#[test]
fn keyboard_and_mouse_kinds_map_without_characters() {
    let log = OwnDispatchLog::new();
    let cases = [
        (
            RawKind::Move { point_px: (-5, 7) },
            SampleKind::Move,
            None,
            Some((-5, 7)),
        ),
        (
            RawKind::ButtonDown {
                button: Button::X2,
                point_px: Some((3, 4)),
            },
            SampleKind::ButtonDown,
            Some(Button::X2),
            Some((3, 4)),
        ),
        (
            RawKind::ButtonUp {
                button: Button::Middle,
                point_px: Some((5, 6)),
            },
            SampleKind::ButtonUp,
            Some(Button::Middle),
            Some((5, 6)),
        ),
        (RawKind::Wheel { point_px: Some((9, 10)) }, SampleKind::Wheel, None, Some((9, 10))),
        (RawKind::KeyDown { vk: 0x41 }, SampleKind::KeyDown, None, None),
        (RawKind::KeyUp { vk: 0x41 }, SampleKind::KeyUp, None, None),
        (RawKind::KeyDown { vk: VK_ESCAPE }, SampleKind::EscapeDown, None, None),
        (RawKind::KeyUp { vk: VK_ESCAPE }, SampleKind::EscapeUp, None, None),
    ];
    for (i, (raw_kind, kind, button, point)) in cases.iter().enumerate() {
        let r = raw(i as u64 + 1, 1_000_000_000 + i as u64 * 1_000_000, *raw_kind, false, 0);
        let s = classify(r, &log);
        assert_eq!(s.source, InputSource::Physical);
        assert_eq!(s.kind, *kind);
        assert_eq!(s.button, *button);
        assert_eq!(s.point_px, *point);
    }
}

#[test]
fn system_events_are_unknown_and_inputless() {
    let log = OwnDispatchLog::new();
    for (i, kind) in [RawKind::HookLost, RawKind::TopologyChanged, RawKind::Overflow].into_iter().enumerate() {
        let r = raw(i as u64 + 1, 10_000_000, kind, false, 0);
        let s = classify(r, &log);
        assert_eq!(s.source, InputSource::Unknown);
        assert_eq!(s.point_px, None);
        assert_eq!(s.button, None);
    }
}

#[test]
fn held_escape_repeats_once_and_rapid_two_presses_count_two() {
    let mut c = Classifier::new();
    let down = |seq, t| raw(seq, t, RawKind::KeyDown { vk: VK_ESCAPE }, false, 0);
    let up = |seq, t| raw(seq, t, RawKind::KeyUp { vk: VK_ESCAPE }, false, 0);

    let s1 = c.ingest(down(1, 1_000_000_000));
    assert_eq!(s1.kind, SampleKind::EscapeDown);
    assert!(!s1.repeat);
    let s2 = c.ingest(down(2, 1_030_000_000));
    assert_eq!(s2.kind, SampleKind::EscapeDown);
    assert!(s2.repeat, "held Esc auto-repeat is marked as repeat");
    let s3 = c.ingest(down(3, 1_060_000_000));
    assert!(s3.repeat);
    let s4 = c.ingest(up(4, 1_100_000_000));
    assert_eq!(s4.kind, SampleKind::EscapeUp);
    assert_eq!(c.esc().presses(), 1);
    assert_eq!(c.esc().repeats(), 2);
    assert!(!c.esc().held());

    // Rapid second press after release.
    let s5 = c.ingest(down(5, 1_200_000_000));
    assert!(!s5.repeat);
    let s6 = c.ingest(up(6, 1_250_000_000));
    assert_eq!(s6.kind, SampleKind::EscapeUp);
    assert_eq!(c.esc().presses(), 2);

    // EscTracker also ignores a stateless repeat flag directly.
    let mut tracker = EscTracker::new();
    let mut rep = s2.clone();
    rep.repeat = true;
    assert_eq!(tracker.observe(&s1), EscEvent::Press);
    assert_eq!(tracker.observe(&rep), EscEvent::RepeatHeld);
    assert_eq!(tracker.observe(&rep), EscEvent::RepeatHeld);
    assert_eq!(tracker.presses(), 1);
}

#[test]
fn key_repeat_and_modifier_state_for_general_keys() {
    let mut c = Classifier::new();
    let kd = |seq, t, vk| raw(seq, t, RawKind::KeyDown { vk }, false, 0);
    let ku = |seq, t, vk| raw(seq, t, RawKind::KeyUp { vk }, false, 0);

    let shift_down = c.ingest(kd(1, 1_000, 0x10));
    assert_eq!(shift_down.kind, SampleKind::KeyDown);
    assert_eq!(shift_down.modifiers.bits(), 4);
    let a1 = c.ingest(kd(2, 2_000, 0x41));
    assert!(!a1.repeat);
    assert_eq!(a1.modifiers.bits(), 4);
    let a2 = c.ingest(kd(3, 3_000, 0x41));
    assert!(a2.repeat);
    let a3 = c.ingest(kd(4, 4_000, 0x41));
    assert!(a3.repeat);
    let a_up = c.ingest(ku(5, 5_000, 0x41));
    assert_eq!(a_up.kind, SampleKind::KeyUp);
    assert!(!a_up.repeat);
    let a4 = c.ingest(kd(6, 6_000, 0x41));
    assert!(!a4.repeat);
    let shift_up = c.ingest(ku(7, 7_000, 0x10));
    assert_eq!(shift_up.modifiers.bits(), 0);
}

#[test]
fn mixed_keyboard_mouse_physical_sequence_preserves_order_and_sources() {
    let log = OwnDispatchLog::new();
    log.record_auto(1, 10_000_000, DispatchKind::ButtonDown(Button::Left));
    let seq = [
        (raw(1, 9_000_000, RawKind::Move { point_px: (1, 1) }, false, 0), InputSource::Physical),
        (raw(2, 10_000_100, RawKind::ButtonDown { button: Button::Left, point_px: Some((2, 2)) }, true, EVENT_TAG), InputSource::OwnInjected),
        (raw(3, 11_000_000, RawKind::KeyDown { vk: 0x41 }, false, 0), InputSource::Physical),
        (raw(4, 12_000_000, RawKind::ButtonUp { button: Button::Left, point_px: Some((2, 2)) }, false, 0), InputSource::Physical),
        (raw(5, 13_000_000, RawKind::KeyDown { vk: 0x42 }, true, 0x99), InputSource::ForeignInjected),
        (raw(6, 14_000_000, RawKind::KeyDown { vk: 0x43 }, true, EVENT_TAG), InputSource::Unknown),
        (raw(7, 15_000_000, RawKind::KeyUp { vk: 0x41 }, false, 0), InputSource::Physical),
    ];
    let out: Vec<(u64, InputSource, SampleKind)> = seq
        .into_iter()
        .map(|(r, expect)| {
            let s = classify(r, &log);
            assert_eq!(s.source, expect, "seq {}", r.seq);
            (s.seq, s.source, s.kind)
        })
        .collect();
    assert_eq!(out.len(), 7);
    assert_eq!(out.iter().map(|x| x.0).collect::<Vec<_>>(), vec![1, 2, 3, 4, 5, 6, 7]);
    assert!(out[1].1 == InputSource::OwnInjected);
}

#[test]
fn clear_drops_pending_dispatch_records_on_session_change() {
    let log = OwnDispatchLog::new();
    log.record_auto(5, 1_000_000_000, DispatchKind::KeyDown { vk: 0x41 });
    assert_eq!(log.pending(), 1);
    log.clear();
    assert_eq!(log.pending(), 0);
    let r = raw(1, 1_000_000_500, RawKind::KeyDown { vk: 0x41 }, true, EVENT_TAG);
    assert_eq!(classify(r, &log).source, InputSource::Unknown);
}
