//! Scenario replays through the real frontend: rates, unequal buffers, fault
//! injection, P4.1 event validity and the `shared/` artefacts for group B.

mod common;

use std::path::PathBuf;

use audio_frontend as af;
use af::replay::{self, Inject, Scenario, T0};
use af::{Fault, FRAME_BYTES};

/// Revokes other than the normal end-of-run `Stopped`.
fn faults(r: &af::replay::ReplayResult) -> Vec<af::Revoke> {
    r.revokes.iter().filter(|rv| rv.reason != Fault::Stopped).cloned().collect()
}

fn tmp_dir(tag: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("p4-audio-frontend-{}-{}", std::process::id(), tag));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

#[test]
fn scenarios_run_at_44100_and_48000_with_960_byte_frames() {
    let combos = [
        (48_000u32, 48_000u32, 48_000u32),
        (44_100, 48_000, 48_000),
        (48_000, 44_100, 48_000),
        (44_100, 44_100, 44_100),
        (44_100, 44_100, 48_000),
        (16_000, 48_000, 48_000),
    ];
    for (din, dout, proc) in combos {
        let s = Scenario { device_in_rate: din, device_out_rate: dout, proc_rate: proc, ..Scenario::default() };
        let r = replay::run(&s);
        assert!(faults(&r).is_empty(), "{din}/{dout}/{proc}: {:?}", r.revokes);
        assert_eq!(r.stats.revokes, 1, "only the normal stop");
        assert_eq!(r.revokes.last().map(|x| x.reason.clone()), Some(Fault::Stopped));
        assert_eq!(r.revokes.last().unwrap().last_seq, r.frames.last().map(|f| f.seq));
        // 2 s minus warm-up (proc blocks × 10 ms).
        let warm_frames = (r.stats.frames_warmup) as usize;
        let expected_min = 100usize.saturating_sub(warm_frames + 2);
        assert!(r.frames.len() >= expected_min && r.frames.len() <= 100, "{din}/{dout}/{proc}: {} frames (warm-up {warm_frames})", r.frames.len());
        for f in &r.frames {
            assert_eq!(f.pcm.len(), 480);
            assert_eq!(f.to_le_bytes().len(), FRAME_BYTES);
        }
        assert!(r.frames.windows(2).all(|w| w[1].first_sample == w[0].first_sample + 480), "{din}/{dout}/{proc}");
        let erle = r.metrics.erle_far_only_db.expect("far-only frames exist");
        assert!(erle >= 20.0, "{din}/{dout}/{proc}: far-only ERLE {erle:.1} dB");
        let near = r.metrics.near_preservation_db.expect("near-only frames exist");
        assert!(near.abs() <= 1.0, "{din}/{dout}/{proc}: near-end preservation {near:.1} dB");
        assert_eq!(r.metrics.onset_leak_frames, 0, "far-end active from the start (warm-up absorbs the transient)");
        // Excess delay beyond the 20 ms frame: 0 when the speaker device rate
        // equals the processor rate; one 10 ms device buffer otherwise, because
        // the resampler's look-ahead means the reference for the last fraction
        // of a capture block only exists once the next render buffer arrives.
        let allowed = if dout == proc { 1 } else { 10 };
        assert!(r.metrics.delay_ms_max <= allowed, "{din}/{dout}/{proc}: excess processing delay {} ms", r.metrics.delay_ms_max);
    }
}

#[test]
fn unequal_buffers_yield_the_same_frames_as_uniform_ones() {
    let uniform = Scenario::default();
    let unequal = Scenario {
        in_buffers: af::replay::BufferPattern::Unequal { min_ms: 3, max_ms: 17, seed: 5 },
        out_buffers: af::replay::BufferPattern::Unequal { min_ms: 2, max_ms: 11, seed: 9 },
        ..Scenario::default()
    };
    let a = replay::run(&uniform);
    let b = replay::run(&unequal);
    assert!(faults(&b).is_empty(), "unequal buffers never revoke: {:?}", b.revokes);
    assert!(b.stats.pending_high_water > 0, "some capture blocks had to wait for the lagging reference");
    assert_eq!(a.frames.len(), b.frames.len(), "same frame count");
    for (x, y) in a.frames.iter().zip(&b.frames) {
        assert_eq!((x.seq, x.first_sample, x.t_ns), (y.seq, y.first_sample, y.t_ns));
        assert_eq!(x.pcm, y.pcm, "phase-continuous resampling: same samples regardless of buffer sizes");
    }
    // Device buffers were really unequal and really different in size.
    assert!(b.capture_buffers != a.capture_buffers || b.render_buffers != a.render_buffers);
    assert!(b.stats.pending_high_water <= 8);
}

#[test]
fn fault_injections_revoke_with_the_right_reason_and_stop_writing() {
    let cases: [(Inject, &str); 5] = [
        (Inject::CaptureGap, "clock_gap"),
        (Inject::DeviceChange, "device_changed"),
        (Inject::ReferenceBreak, "reference_lost"),
        (Inject::Overflow, "overflow"),
        (Inject::RevokeInCallback, "denied"),
    ];
    for (inject, code) in cases {
        let s = Scenario::default().with_fault(700, inject);
        let r = replay::run(&s);
        let revokes = faults(&r);
        assert_eq!(revokes.len(), 1, "{inject:?}: {:?}", r.revokes);
        let rv = &revokes[0];
        assert_eq!(rv.reason.code(), code, "{inject:?}: {}", rv.reason);
        // The revoke happened at the fault time: the last frame was emitted
        // before 700 ms + the latency of detection, nothing after 900 ms.
        let last_t = rv.last_seq.map(|seq| r.frames.iter().find(|f| f.seq == seq).unwrap().t_ns);
        if let Some(t) = last_t {
            assert!(t < T0 + 900 * replay::MS, "{inject:?}: last frame at {} ms", (t - T0) / replay::MS);
        }
        assert_eq!(rv.last_seq, r.frames.last().map(|f| f.seq), "{inject:?}: last_seq names the last delivered frame");
        if inject == Inject::Overflow {
            assert_eq!(rv.reason, Fault::Overflow { dropped: 6 });
        }
        assert_eq!(r.stats.revokes, 1, "a revoked stream is not revoked again by stop");
        assert_eq!(r.stats.frames_out, r.frames.len() as u64);
        // Events: one capture.changed, then a capture.revoked with the code.
        let events = &r.events;
        assert!(events[0].contains("\"event\":\"capture.changed\""));
        let revoked = events.iter().find(|e| e.contains("\"event\":\"capture.revoked\"")).expect("revoked event");
        assert!(revoked.contains(&format!("\"reason\":\"{code}\"")), "{revoked}");
        let report = af::event::validate_stream(events.iter().map(String::as_str));
        assert_eq!(report.violations.len(), 0, "{inject:?}: {:?}", report.violations);
    }
}

#[test]
fn unsupported_canceller_scenario_emits_nothing() {
    let s = Scenario { aec: af::AecChoice::Unsupported, ..Scenario::default() };
    let r = replay::run(&s);
    assert!(r.frames.is_empty() && r.revokes.is_empty());
    assert_eq!(r.stats.frames_out, 0);
    assert_eq!(r.stats.streams, 0, "start refused, so no stream was counted");
}

#[test]
fn replay_events_are_valid_p41_lines() {
    let r = replay::run(&Scenario::default());
    assert!(!r.events.is_empty());
    let report = af::event::validate_stream(r.events.iter().map(String::as_str));
    assert_eq!(report.ok, r.events.len(), "{:?}", report.violations);
    assert_eq!(report.by_result[0], ("ok", r.events.len() as usize));
    assert!(r.events.iter().any(|e| e.contains("\"event\":\"timebase.sample\"")));
    assert!(r.events.iter().all(|e| e.contains("\"producer\":\"A\"") && e.contains("\"level\":\"L1\"") && e.contains("\"source\":\"synthetic\"")));
    // Nothing private in the events.
    for e in &r.events {
        for bad in ["pcm", "device_id", "token", "\\Users\\", "{0.0.0"] {
            assert!(!e.contains(bad), "{e}");
        }
    }
    // Frames are never written into events.
    assert!(r.events.iter().all(|e| e.len() < 1_024), "events are small and carry no audio");
}

#[test]
fn late_onset_transient_is_bounded() {
    let r = replay::run(&Scenario::late_onset());
    assert!(faults(&r).is_empty(), "{:?}", r.revokes);
    // The canceller has to find the delay and converge when the far-end
    // starts at 600 ms; a few frames of echo leak during that transient.
    assert!(r.metrics.onset_leak_frames <= 4, "onset leak {} frames ({} ms)", r.metrics.onset_leak_frames, r.metrics.onset_leak_frames * 20);
    let erle = r.metrics.erle_far_only_db.unwrap();
    assert!(erle >= 15.0, "far-only ERLE over the segment {erle:.1} dB (includes the transient)");
}

#[test]
fn double_talk_scenario_preserves_the_near_end() {
    let r = replay::run(&Scenario::double_talk());
    assert!(faults(&r).is_empty(), "{:?}", r.revokes);
    assert!(r.metrics.double_talk_frames >= 30);
    let delta = r.metrics.double_talk_delta_db.unwrap();
    assert!(delta.abs() <= 1.5, "near-end level during double-talk {delta:.1} dB");
    assert!(r.stats.aec.double_talk_blocks > 0, "{:?}", r.stats.aec);
    assert_eq!(r.stats.aec.delay_changes, 0, "the delay never moved during double-talk");
}

#[test]
fn shared_artifacts_for_group_b_are_consistent() {
    let dir = tmp_dir("shared");
    // Wrap, a withheld gap and a late arrival in one artefact set.
    let s = Scenario {
        first_seq: u32::MAX - 3,
        withhold: vec![10, 11],
        late_frames: vec![(20, 7 * replay::MS)],
        duration_ms: 1_200,
        ..Scenario::default()
    };
    let r = replay::run(&s);
    let shared = replay::write_shared(&dir, &s, &r).unwrap();
    assert_eq!(shared.frames_total, r.frames.len() as u64);
    assert_eq!(shared.frames_delivered, shared.frames_total - 2);
    assert_eq!(shared.withheld, vec![10, 11]);
    assert!(shared.wrap, "seq wrapped past u32::MAX");
    assert_eq!(shared.first_seq, u32::MAX - 3);

    let pcm = std::fs::read(dir.join("out.pcm")).unwrap();
    assert_eq!(pcm.len() as u64, shared.bytes);
    assert_eq!(pcm.len() as u64, shared.frames_delivered * FRAME_BYTES as u64, "cumulative length = frames × 960");
    // FNV-1a of the file matches the manifest.
    let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
    for b in &pcm {
        hash ^= *b as u64;
        hash = hash.wrapping_mul(0x0000_0100_0000_01b3);
    }
    assert_eq!(hash, shared.pcm_fnv1a64);

    let index = std::fs::read_to_string(dir.join("frames.jsonl")).unwrap();
    let lines: Vec<&str> = index.lines().collect();
    assert_eq!(lines.len() as u64, shared.frames_delivered);
    let mut prev_seq: Option<u32> = None;
    let mut prev_first: Option<u64> = None;
    let mut bytes_seen = 0u64;
    let mut saw_gap = false;
    let mut saw_wrap = false;
    let mut arrived_late = 0;
    for line in &lines {
        let v = af::json::Json::parse(line).unwrap();
        let seq = v.get("seq").and_then(af::json::Json::as_i64).unwrap() as u32;
        let first = v.get("first_sample").and_then(af::json::Json::as_i64).unwrap() as u64;
        let bytes = v.get("bytes").and_then(af::json::Json::as_i64).unwrap() as u64;
        let result = v.get("result").and_then(af::json::Json::as_str).unwrap();
        let t_ns = v.get("t_ns").and_then(af::json::Json::as_i64).unwrap() as u64;
        let arrive = v.get("arrive_at_ns").and_then(af::json::Json::as_i64).unwrap() as u64;
        let emitted = v.get("emitted_at_ns").and_then(af::json::Json::as_i64).unwrap() as u64;
        assert_eq!(bytes, FRAME_BYTES as u64);
        assert_eq!(result, "ok");
        assert!(arrive >= emitted && emitted >= t_ns);
        if arrive - emitted > 0 {
            assert_eq!(arrive - emitted, 7 * replay::MS, "the injected late delay");
            arrived_late += 1;
        }
        bytes_seen += bytes;
        if let Some(p) = prev_seq {
            match af::missing_between(p, seq) {
                Some(0) => assert_eq!(first, prev_first.unwrap() + 480, "adjacent frames cover adjacent sample ranges"),
                Some(missing) => {
                    saw_gap = true;
                    assert_eq!(missing, 2, "two withheld frames in a row");
                    assert_eq!(first, prev_first.unwrap() + 3 * 480, "the gap is locatable on the sample axis too");
                }
                None => panic!("seq went backwards"),
            }
            if seq < p {
                saw_wrap = true;
            }
        }
        prev_seq = Some(seq);
        prev_first = Some(first);
    }
    assert_eq!(bytes_seen, pcm.len() as u64);
    assert!(saw_gap, "the withheld frames show up as a gap");
    assert!(saw_wrap, "the index crosses u32::MAX → 0");
    assert_eq!(arrived_late, 1, "exactly one late frame");
    let manifest = af::json::Json::parse(&std::fs::read_to_string(dir.join("manifest.json")).unwrap()).unwrap();
    assert_eq!(manifest.get("frames_delivered").and_then(af::json::Json::as_i64), Some(shared.frames_delivered as i64));
    assert_eq!(manifest.get("fnv1a64").and_then(af::json::Json::as_str), Some(format!("{hash:016x}").as_str()));
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn scenario_json_round_trips_and_rejects_bad_input() {
    let good = af::json::Json::parse(
        r#"{"name":"x","device_in_rate":44100,"proc_rate":48000,"in_buffers":{"min_ms":3,"max_ms":9,"seed":2},
            "far":{"start_ms":0,"end_ms":900,"amplitude":0.5},"near":null,"aec":"replay",
            "fault":{"at_ms":500,"inject":"reference_break"},"withhold":[3],"late_frames":[[4,1000000]]}"#,
    )
    .unwrap();
    let s = Scenario::from_json(&good).unwrap();
    assert_eq!(s.name, "x");
    assert_eq!(s.device_in_rate, 44_100);
    assert!(matches!(s.in_buffers, af::replay::BufferPattern::Unequal { min_ms: 3, max_ms: 9, seed: 2 }));
    assert!(s.near.active_at_ms(10) == false && s.near.amplitude == 0.0);
    assert_eq!(s.fault.map(|f| f.inject), Some(Inject::ReferenceBreak));
    assert_eq!(s.withhold, vec![3]);
    assert_eq!(s.late_frames, vec![(4, 1_000_000)]);
    for bad in [
        r#"{"proc_rate":44101}"#,
        r#"{"aec":"magic"}"#,
        r#"{"fault":{"at_ms":5,"inject":"explode"}}"#,
        r#"{"channels":0}"#,
        r#"{"late_frames":[[1,-2]]}"#,
        r#"{"in_buffers":"fast"}"#,
    ] {
        let v = af::json::Json::parse(bad).unwrap();
        assert!(Scenario::from_json(&v).is_err(), "{bad} accepted");
    }
    // Default JSON and an empty object both give the default scenario.
    assert_eq!(Scenario::from_json(&af::json::Json::obj(vec![])).unwrap(), Scenario::default());
}
