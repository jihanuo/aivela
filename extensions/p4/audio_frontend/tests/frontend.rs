//! Frontend behaviour on a virtual clock: framing, continuity, revokes,
//! restart, epochs and the explicit `Unsupported`.

mod common;

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use audio_frontend as af;
use af::{AecChoice, Fault, Frame, RenderState};

use common::{frame_rms, noise, Harness, BLOCK, MS, RATE, T0};

fn all_frames_are_960_bytes(frames: &[Frame]) {
    assert!(!frames.is_empty(), "expected frames");
    for f in frames {
        assert_eq!(f.pcm.len(), 480);
        assert_eq!(f.to_le_bytes().len(), 960);
        let bytes = f.to_le_bytes();
        for (i, s) in f.pcm.iter().enumerate() {
            assert_eq!(&bytes[i * 2..i * 2 + 2], &s.to_le_bytes());
        }
    }
}

#[test]
fn frames_are_480_samples_960_bytes_and_contiguous() {
    let mut h = Harness::new(Harness::default_config());
    let key = h.start(1);
    assert_eq!(h.frontend.identity(), Some(key));
    h.run(120, |pos, buf| {
        for (i, v) in buf.iter_mut().enumerate() {
            *v = ((pos + i as u64) % 96_000) as f32 / 96_000.0 * 0.8 - 0.4; // 2 s sawtooth
        }
    });
    let frames = h.frames();
    all_frames_are_960_bytes(&frames);
    // Warm-up (300 ms = 30 blocks) is not emitted; everything after is one
    // 20 ms frame per two 10 ms blocks.
    let warm = h.frontend.warmup_ns() / MS / 10; // in blocks
    assert_eq!(frames.len() as u64, (120 - warm) / 2, "warm-up blocks {warm}");
    assert_eq!(h.frontend.stats().frames_warmup, warm / 2);
    for (i, f) in frames.iter().enumerate() {
        assert_eq!(f.key, key);
        assert_eq!(f.first_sample, i as u64 * 480);
        assert_eq!(af::sample_range(f), (i as u64 * 480, i as u64 * 480 + 480));
        assert_eq!(f.seq, i as u32);
    }
    // Monotonic sample time; the first trusted frame starts at the 300 ms
    // warm-up boundary minus the resampler group delay (11.5 proc samples).
    let latency = 11_500_000_000u64 / 48_000; // 11.5 samples at 48 kHz, in ns
    let boundary = T0 + 300 * MS;
    assert!(frames[0].t_ns + latency + 1_000 >= boundary && frames[0].t_ns + latency < boundary + MS, "first frame at {:?}", frames[0].t_ns);
    assert!(frames.windows(2).all(|w| w[0].t_ns < w[1].t_ns));
    // Sample continuity across frame boundaries on the ramp (except the
    // sawtooth wrap, which happens once per 2 s = every 100 frames).
    let boundary_ok = frames.windows(2).all(|w| {
        let a = w[0].pcm[479] as f32;
        let b = w[1].pcm[0] as f32;
        let d = b - a;
        (0.0..=12.0).contains(&d) || d < -10_000.0
    });
    assert!(boundary_ok, "ramp continues across frames");
}

#[test]
fn long_stream_keeps_sample_positions_and_bounded_state() {
    // Ten minutes of virtual audio in 10 ms buffers.
    let mut h = Harness::new(Harness::default_config());
    h.start(1);
    let blocks: usize = 60 * 600; // 600 s
    h.run(blocks, |pos, buf| {
        for (i, v) in buf.iter_mut().enumerate() {
            *v = ((pos + i as u64) % 96_000) as f32 / 96_000.0 * 0.8 - 0.4;
        }
    });
    let frames = h.frames();
    let warm = h.frontend.warmup_ns() / MS / 10;
    assert_eq!(frames.len() as u64, (blocks as u64 - warm) / 2, "one 20 ms frame per two 10 ms blocks after warm-up");
    let last = frames.last().unwrap();
    assert_eq!(last.first_sample, (frames.len() as u64 - 1) * 480);
    let latency = 11_500_000_000u64 / 48_000;
    let want = T0 + (warm as u64 + last.first_sample / 240) * 10 * MS;
    assert!(last.t_ns + latency + 1_000 >= want && last.t_ns + latency <= want, "{} vs {want}", last.t_ns + latency);
    let stats = h.frontend.stats();
    assert_eq!(stats.frames_out, frames.len() as u64);
    assert_eq!(stats.pending_high_water, 0, "nothing ever waited");
    assert_eq!(stats.revokes, 0);
    assert!(h.revokes().is_empty());
}

#[test]
fn seq_wraps_at_u32_max_while_first_sample_increases() {
    let cfg = af::Config { first_seq: u32::MAX - 2, ..Harness::default_config() };
    let mut h = Harness::new(cfg);
    h.start(1);
    h.run(60, |_, _| {});
    let frames = h.frames();
    assert!(frames.len() >= 4, "frames {}", frames.len());
    let seqs: Vec<u32> = frames.iter().map(|f| f.seq).collect();
    assert_eq!(&seqs[..5], &[u32::MAX - 2, u32::MAX - 1, u32::MAX, 0, 1]);
    assert!(frames.windows(2).all(|w| w[1].first_sample == w[0].first_sample + 480));
    // Consumers locate loss through the wrap.
    assert_eq!(af::missing_between(u32::MAX, 0), Some(0));
    assert_eq!(af::missing_between(u32::MAX, 2), Some(2));
    assert_eq!(af::missing_between(5, 5), None);
    assert_eq!(af::missing_between(7, 3), None, "an old frame is not a gap");
}

#[test]
fn warm_up_uses_a_long_enough_reference_window() {
    let h = Harness::new(Harness::default_config());
    // Default canceller: 240 ms max delay + 40 ms history + 10 ms block.
    assert_eq!(h.frontend.warmup_ns(), 300 * MS);
    let cfg = af::Config { warmup_ms: 1_000, ..Harness::default_config() };
    let h2 = Harness::new(cfg);
    assert_eq!(h2.frontend.warmup_ns(), 1_000 * MS, "never shorter than configured");
}

#[test]
fn capture_gap_rewinds_and_skew_revoke_with_clock_gap() {
    // Position gap: one buffer is missing.
    let mut h = Harness::new(Harness::default_config());
    let key = h.start(1);
    h.idle(40);
    let zeros = vec![0.0; BLOCK];
    // The reference is ahead: render covers [0, 420 ms).
    let _ = h.render_silence(2 * BLOCK);
    let block = af::InputBlock { device_epoch: 1, first_sample: 40 * 480 + 480, t_ns: T0 + 41 * 10 * MS, rate: RATE, channels: 1, pcm: &zeros };
    let err = h.frontend.capture(block).unwrap_err();
    assert!(matches!(err, Fault::ClockGap(_)) && err.detail().contains("480 samples"), "{err}");
    let revokes = h.revokes();
    assert_eq!(revokes.len(), 1);
    assert_eq!(revokes[0].key, key);
    assert!(matches!(revokes[0].reason, Fault::ClockGap(_)));
    assert_eq!(revokes[0].last_seq, Some(4), "5 frames (warm-up 300 ms) emitted before the gap: 400 ms → frames 0..5");
    assert!(!h.frontend.authorized(key));
    assert_eq!(h.frontend.identity(), None);
    // Further blocks under the old stream produce nothing.
    h.in_pos = 41 * 480;
    let _ = h.capture(&zeros);
    assert_eq!(h.frames().len(), 5);

    // Timestamp skew: positions continue, the clock jumps 100 ms.
    let mut h = Harness::new(Harness::default_config());
    h.start(1);
    h.idle(40);
    // The reference is ahead far enough that the (late-stamped) block is
    // processed at once instead of being held.
    let _ = h.render_silence(12 * BLOCK);
    let block = af::InputBlock { device_epoch: 1, first_sample: 40 * 480, t_ns: T0 + 40 * 10 * MS + 100 * MS, rate: RATE, channels: 1, pcm: &zeros };
    let err = h.frontend.capture(block).unwrap_err();
    assert!(matches!(err, Fault::ClockGap(_)) && err.detail().contains("skew"), "{err}");
    assert_eq!(h.revokes().len(), 1);

    // Position rewind (a repeated buffer).
    let mut h = Harness::new(Harness::default_config());
    h.start(1);
    h.idle(40);
    let _ = h.render_silence(BLOCK);
    let block = af::InputBlock { device_epoch: 1, first_sample: 39 * 480, t_ns: T0 + 39 * 10 * MS, rate: RATE, channels: 1, pcm: &zeros };
    let err = h.frontend.capture(block).unwrap_err();
    assert!(matches!(err, Fault::ClockGap(_)) && err.detail().contains("rewound"), "{err}");
    assert_eq!(h.revokes().len(), 1);
}

#[test]
fn device_drift_against_the_monotonic_clock_revoke() {
    let cfg = af::Config { warmup_ms: 100, ..Harness::default_config() };
    let mut h = Harness::new(cfg);
    h.start(1);
    // 1 % fast device: each 480-sample buffer is stamped 1 % earlier than nominal.
    let mut pos = 0u64;
    let zeros = [0.0f32; BLOCK];
    let mut revoked = None;
    for i in 0..400u64 {
        let t = T0 + pos * 1_000_000_000 / 48_480;
        // The speaker clock is nominal; only the microphone clock runs fast.
        let t_render = T0 + pos * 1_000_000_000 / 48_000;
        let _ = h.frontend.render(af::RenderBlock { device_epoch: 1, first_sample: pos, t_ns: t_render, rate: RATE, channels: 1, state: RenderState::KnownSilence, pcm: &zeros });
        let r = h.frontend.capture(af::InputBlock { device_epoch: 1, first_sample: pos, t_ns: t, rate: RATE, channels: 1, pcm: &zeros });
        pos += 480;
        if let Err(e) = r {
            revoked = Some((i, e));
            break;
        }
    }
    let (i, e) = revoked.expect("drift must revoke");
    assert!(matches!(e, Fault::ClockGap(_)) && e.detail().contains("drift"), "{e}");
    assert!(i * 10 >= 2_000, "drift is judged only after the observation window (revoked at {} ms)", i * 10);
}

#[test]
fn device_generation_change_revokes_and_needs_rebind() {
    let mut h = Harness::new(Harness::default_config());
    let key = h.start(1);
    h.idle(40);
    let zeros = vec![0.0; BLOCK];
    let _ = h.render_silence(BLOCK);
    let block = af::InputBlock { device_epoch: 2, first_sample: h.in_pos, t_ns: T0 + h.in_pos * 1_000_000_000 / RATE as u64, rate: RATE, channels: 1, pcm: &zeros };
    let err = h.frontend.capture(block).unwrap_err();
    assert!(matches!(err, Fault::DeviceChanged(_)), "{err}");
    assert_eq!(h.revokes().len(), 1);
    assert!(!h.frontend.authorized(key));
    // Restarting without rebinding is possible but binds the old generations;
    // rebinding is refused while streaming and accepted afterwards.
    h.in_pos = 0;
    h.out_pos = 0;
    let key2 = h.start(2);
    assert!(h.frontend.rebind(2, 2, RATE, RATE).is_err(), "cannot rebind while streaming");
    let _ = h.frontend.stop();
    assert!(h.frontend.rebind(2, 2, RATE, RATE).is_ok());
    let key3 = h.start(3);
    assert_ne!(key2, key3, "generations are part of the key");
    assert!(!h.frontend.authorized(key) && !h.frontend.authorized(key2));
    assert!(h.frontend.authorized(key3));
    // A render block from the old output generation now fails explicitly.
    let stale = af::RenderBlock { device_epoch: 1, first_sample: 0, t_ns: T0, rate: RATE, channels: 1, state: RenderState::Data, pcm: &zeros };
    let err = h.frontend.render(stale).unwrap_err();
    assert!(matches!(err, Fault::DeviceChanged(_)));
    assert_eq!(h.revokes().len(), 3, "capture epoch, stop, then the stale render revoked the new stream");
    assert!(matches!(h.revokes()[2].reason, Fault::DeviceChanged(_)));
}

#[test]
fn render_gap_policy_revoke_or_fill() {
    // Default: a hole in the speaker timeline is a lost reference.
    let mut h = Harness::new(Harness::default_config());
    h.start(1);
    h.idle(40);
    // Skip one render buffer.
    h.out_pos += 480;
    let err = h.render_silence(BLOCK).unwrap_err();
    assert!(matches!(err, Fault::ReferenceLost(_)) && err.detail().contains("render gap"), "{err}");
    assert_eq!(h.revokes().len(), 1);

    // FillSilence: the hole is known silence and the stream continues.
    let cfg = af::Config { reference_gap_policy: af::GapPolicy::FillSilence, ..Harness::default_config() };
    let mut h = Harness::new(cfg);
    h.start(1);
    h.idle(40);
    h.out_pos += 480;
    h.render_silence(BLOCK).expect("hole filled with known silence");
    let before = h.frames().len();
    h.idle(20);
    assert!(h.frames().len() > before, "frames keep coming");
    assert_eq!(h.frontend.stats().render_gap_fills, 1);
    assert_eq!(h.frontend.stats().render_gap_fill_samples, 480);
    assert!(h.revokes().is_empty());
}

#[test]
fn reference_break_revokes_and_old_epoch_stays_dead() {
    let mut h = Harness::new(Harness::default_config());
    let key = h.start(1);
    h.idle(40);
    let before = h.frames().len();
    assert!(before > 0);
    // The speaker path stops delivering while the microphone keeps going.
    let zeros = vec![0.0; BLOCK];
    let mut revoked_at = None;
    for i in 0..40 {
        let r = h.capture(&zeros);
        if let Err(e) = r {
            revoked_at = Some((i, e));
            break;
        }
    }
    let (i, e) = revoked_at.expect("a stalled reference must revoke");
    assert!(matches!(e, Fault::ReferenceLost(_)), "{e}");
    assert!(i <= 8, "revoked once the bounded pending queue filled (after {i} blocks)");
    assert_eq!(h.frontend.stats().pending_high_water, 8, "the bounded queue filled exactly");
    let revokes = h.revokes();
    assert_eq!(revokes.len(), 1);
    assert_eq!(revokes[0].key, key);
    assert_eq!(revokes[0].last_seq, h.frames().last().map(|f| f.seq));
    assert_eq!(h.frames().len(), before, "held blocks were dropped at revoke, never written");
    // Old epoch: nothing trusted any more.
    assert!(!h.frontend.authorized(key));
    assert_eq!(h.frontend.identity(), None);
    assert_eq!(h.frontend.capture_epoch(), None);
    for _ in 0..10 {
        let _ = h.step(&zeros);
    }
    assert_eq!(h.frames().len(), before);
    // Restart needs a newer capture epoch; the old one is refused.
    assert!(matches!(h.frontend.start(&[0x11; 32], 1), Err(Fault::Denied(_))));
    h.in_pos = 0;
    h.out_pos = 0;
    let key2 = h.start(2);
    assert_ne!(key, key2);
    assert!(h.frontend.authorized(key2));
    assert_eq!(h.frontend.capture_epoch(), Some(2));
    // The reference was reset at start: the first capture waits for render.
    h.idle(40);
    assert!(h.frames().len() > before);
}

#[test]
fn overflow_revokes_from_the_device_layer() {
    let mut h = Harness::new(Harness::default_config());
    let key = h.start(1);
    h.idle(40);
    // The device layer noticed its bounded queue dropping blocks.
    let q: af::queue::BoundedQueue<u64> = af::queue::BoundedQueue::with_capacity(4);
    for i in 0..6 {
        let _ = q.push(i);
    }
    assert_eq!(q.dropped(), 2);
    h.frontend.revoke(Fault::Overflow { dropped: q.dropped() });
    let revokes = h.revokes();
    assert_eq!(revokes.len(), 1);
    assert_eq!(revokes[0].reason, Fault::Overflow { dropped: 2 });
    assert_eq!(revokes[0].key, key);
    assert!(!h.frontend.authorized(key));
    // Idempotent: a second revoke emits nothing.
    h.frontend.revoke(Fault::Overflow { dropped: 99 });
    assert_eq!(h.revokes().len(), 1);
    // A sink that rejects a frame also revokes with overflow.
    let sink_rejects = Arc::new(AtomicU64::new(0));
    let counter = sink_rejects.clone();
    let mut fe = af::Frontend::open_with_clock(
        Harness::default_config(),
        Box::new(move |out: af::Out| -> Result<(), Fault> {
            if let af::Out::Frame(_) = out {
                counter.fetch_add(1, Ordering::SeqCst);
                return Err(Fault::Overflow { dropped: 1 });
            }
            Ok(())
        }),
        Box::new(af::clock::VirtualClock::new(T0)),
    )
    .unwrap();
    let key = fe.start(&[0x22; 16], 1).unwrap();
    let zeros = vec![0.0; BLOCK];
    for i in 0..40 {
        let t = T0 + i as u64 * 10 * MS;
        let _ = fe.render(af::RenderBlock { device_epoch: 1, first_sample: i as u64 * 480, t_ns: t, rate: RATE, channels: 1, state: RenderState::KnownSilence, pcm: &zeros });
        let _ = fe.capture(af::InputBlock { device_epoch: 1, first_sample: i as u64 * 480, t_ns: t, rate: RATE, channels: 1, pcm: &zeros });
    }
    let _ = key;
    assert_eq!(sink_rejects.load(Ordering::SeqCst), 1, "one rejected frame, then revoke");
    assert_eq!(fe.stats().sink_rejects, 1);
    assert_eq!(fe.stats().revokes, 1);
    assert!(!fe.is_streaming());
}

#[test]
fn revoke_inside_the_sink_callback_stops_at_once() {
    let mut h = Harness::new(Harness::default_config());
    let key = h.start(1);
    h.idle(40);
    let handle = h.frontend.revoke_handle();
    // The host withdraws the stream "during" delivery: set the flag, then
    // the next processing call must revoke before emitting anything more.
    let before = h.frames().len();
    handle.revoke(Fault::Denied("locked".into()));
    assert!(handle.requested());
    let zeros = vec![0.0; BLOCK];
    let (r, c) = h.step(&zeros);
    assert_eq!(r.unwrap_err(), Fault::Denied("locked".into()), "the first call after the revoke withdraws");
    assert_eq!(c.unwrap_err(), Fault::NotStarted);
    assert_eq!(h.frames().len(), before, "no frame after the revoke");
    let revokes = h.revokes();
    assert_eq!(revokes.len(), 1);
    assert_eq!(revokes[0].reason, Fault::Denied("locked".into()));
    assert_eq!(revokes[0].last_seq, h.frames().last().map(|f| f.seq));
    assert!(!h.frontend.authorized(key));
    // The handle can be reused for a later stream.
    let key2 = h.start(2);
    h.idle(40);
    assert!(h.frontend.authorized(key2));
    assert_eq!(h.revokes().len(), 1);
}

#[test]
fn stop_is_idempotent_and_restart_leaves_no_residue() {
    let mut h = Harness::new(Harness::default_config());
    let key = h.start(1);
    h.idle(60);
    let frames_before = h.frames().len();
    assert!(frames_before > 0);
    assert_eq!(h.frontend.stop().unwrap(), ());
    assert_eq!(h.frontend.stop().unwrap(), ());
    assert_eq!(h.frontend.stop().unwrap(), ());
    let revokes = h.revokes();
    assert_eq!(revokes.len(), 1, "exactly one revoke for the first stop");
    assert_eq!(revokes[0].reason, Fault::Stopped);
    assert_eq!(revokes[0].last_seq, h.frames().last().map(|f| f.seq));
    assert!(!h.frontend.authorized(key));
    assert_eq!(h.frontend.identity(), None);
    let zeros = vec![0.0; BLOCK];
    // After stop, capture is refused and nothing is written.
    let err = h.capture(&zeros).unwrap_err();
    assert_eq!(err, Fault::NotStarted);
    assert_eq!(h.frames().len(), frames_before);
    // Render still primes the reference without error.
    h.render_silence(BLOCK).unwrap();
    // Restart with a fresh nonce and a newer epoch: nothing from the old
    // stream survives (the first frames are the new silence, the sequence
    // restarts, the old key stays dead).
    h.in_pos = 0;
    h.out_pos = 0;
    let key2 = h.start(2);
    assert_ne!(key, key2);
    let count = h.frames().len();
    h.idle(60);
    let fresh = &h.frames()[count..];
    assert!(fresh.len() >= 15);
    assert_eq!(fresh[0].seq, 0);
    assert_eq!(fresh[0].first_sample, 0);
    assert!(fresh.iter().all(|f| f.key == key2 && f.pcm.iter().all(|s| *s == 0)), "no residual audio");
    assert_eq!(h.revokes().len(), 1, "no extra revoke from the restart");
}

#[test]
fn restart_requires_a_new_nonce_enough_entropy_and_newer_epoch() {
    let mut h = Harness::new(Harness::default_config());
    assert!(matches!(h.frontend.start(&[1, 2, 3], 1), Err(Fault::Denied(_))), "nonce too short");
    let key = h.start(5);
    assert!(matches!(h.frontend.start(&[0x11; 32], 6), Err(Fault::Denied(_))), "already streaming");
    h.frontend.revoke(Fault::Denied("test".into()));
    assert!(matches!(h.frontend.start(&[0x11; 32], 5), Err(Fault::Denied(_))), "same epoch");
    assert!(matches!(h.frontend.start(&[0x11; 32], 4), Err(Fault::Denied(_))), "older epoch");
    let key2 = h.start(6);
    assert_ne!(key, key2);
    // The nonce is part of the key.
    let key3 = {
        h.frontend.revoke(Fault::Denied("test".into()));
        h.frontend.start(&[0x12; 32], 7).unwrap()
    };
    let other = {
        let mut h2 = Harness::new(Harness::default_config());
        h2.frontend.start(&[0x13; 32], 7).unwrap()
    };
    assert_ne!(key3.to_hex(), other.to_hex(), "different nonce → different key (same epochs)");
}

#[test]
fn unsupported_canceller_refuses_to_start_and_writes_nothing() {
    let cfg = af::Config { aec: AecChoice::Unsupported, ..Harness::default_config() };
    let mut h = Harness::new(cfg);
    let err = h.frontend.start(&[0x11; 32], 1).unwrap_err();
    assert!(matches!(err, Fault::Unsupported(_)), "{err}");
    assert_eq!(h.frontend.identity(), None);
    assert_eq!(h.frontend.capture_epoch(), None);
    h.idle(40);
    assert!(h.frames().is_empty(), "nothing passed through");
    assert!(h.revokes().is_empty());
    assert_eq!(h.frontend.stats().frames_out, 0);
}

#[test]
fn pure_playback_after_convergence_is_silent_at_the_vad_threshold() {
    // Far-end noise, echo at 80 ms, no near-end: after warm-up the frames
    // must be below a −45 dBFS energy gate (zero VAD triggers).
    let mut h = Harness::new(Harness::default_config());
    h.start(1);
    let delay: u64 = 80 * 48; // 80 ms in samples
    let far_signal = |x: i64| -> f32 { if x < 0 { 0.0 } else { 0.5 * noise(7, x as u64) } };
    let mut buf = vec![0.0f32; BLOCK];
    for _ in 0..150 {
        let out_pos = h.out_pos;
        let in_pos = h.in_pos;
        for (i, v) in buf.iter_mut().enumerate() {
            *v = far_signal(out_pos as i64 + i as i64);
        }
        let far = buf.clone();
        for (i, v) in buf.iter_mut().enumerate() {
            *v = far_signal(in_pos as i64 + i as i64 - delay as i64) + 0.3 * far_signal(in_pos as i64 + i as i64 - delay as i64 - 7);
        }
        let _ = h.render(&far, RenderState::Data);
        let _ = h.capture(&buf);
    }
    let frames = h.frames();
    let total = frames.len();
    assert_eq!(total, 60, "(1500 ms − 300 ms warm-up) / 20 ms");
    let mut echo_frames_above = 0;
    for f in &frames[10..] {
        if frame_rms(f) > 10f32.powf(-45.0 / 20.0) {
            echo_frames_above += 1;
        }
    }
    let report = h.frontend.last_aec_report().unwrap();
    assert!(report.converged, "{report:?}");
    assert_eq!(report.delay_samples, Some(80 * 48), "bulk delay found");
    assert_eq!(echo_frames_above, 0, "echo frames above −45 dBFS after convergence");
    let stats = h.frontend.stats();
    assert!(stats.aec.mean_erle_cb() >= 2_000.0, "mean ERLE {:.1} dB", stats.aec.mean_erle_cb() / 100.0);
    assert_eq!(h.revokes().len(), 0);
}

#[test]
fn near_end_passes_through_when_nothing_is_played() {
    let mut h = Harness::new(Harness::default_config());
    h.start(1);
    h.run(80, |pos, buf| {
        for (i, v) in buf.iter_mut().enumerate() {
            *v = 0.4 * noise(11, pos + i as u64);
        }
    });
    let frames = h.frames();
    assert_eq!(frames.len(), 25); // (800 ms − 300 ms warm-up) / 20 ms
    // With a silent reference the canceller leaves the block untouched, so
    // each frame is exactly the sinc-resampled input (±1 LSB).
    let input: Vec<f32> = (0..80 * 480).map(|i| 0.4 * noise(11, i)).collect();
    let mut res = af::resample::SincResampler::new(48_000, 24_000);
    let mut expected = Vec::new();
    res.push(&input, &mut expected);
    let warm_frames = h.frontend.warmup_ns() / MS / 20;
    for (k, f) in frames.iter().enumerate() {
        let m0 = (warm_frames + k as u64) * 480;
        for j in 0..480 {
            let want = (expected[(m0 + j as u64) as usize].clamp(-1.0, 1.0) * 32767.0).round() as i32;
            assert!((f.pcm[j] as i32 - want).abs() <= 1, "frame {k} sample {j}: {} vs {want}", f.pcm[j]);
        }
    }
    let stats = h.frontend.stats();
    assert_eq!(stats.aec.adapted_blocks, 0, "nothing to adapt to");
    assert_eq!(stats.aec.held_blocks, 0);
    assert!(stats.aec.erle_blocks == 0);
}

#[test]
fn double_talk_keeps_the_near_end() {
    // Far-end noise from the start, echo at 60 ms (gain 0.1), near-end speech
    // from 400 ms (0.5): 20 dB above the echo, no clipping.
    let mut h = Harness::new(Harness::default_config());
    h.start(1);
    let delay: i64 = 60 * 48;
    let far_signal = |x: i64| -> f32 { if x < 0 { 0.0 } else { 0.5 * noise(5, x as u64) } };
    let near_signal = |x: u64| -> f32 { if x >= 400 * 48 { 0.5 * noise(13, x) } else { 0.0 } };
    let mut buf = vec![0.0f32; BLOCK];
    for _ in 0..80 {
        let out_pos = h.out_pos as i64;
        let in_pos = h.in_pos as i64;
        for (i, v) in buf.iter_mut().enumerate() {
            *v = far_signal(out_pos + i as i64);
        }
        let far = buf.clone();
        for (i, v) in buf.iter_mut().enumerate() {
            let x = in_pos + i as i64;
            *v = 0.1 * far_signal(x - delay) + near_signal(x as u64);
        }
        let _ = h.render(&far, RenderState::Data);
        let _ = h.capture(&buf);
    }
    let stats = h.frontend.stats();
    assert!(stats.aec.double_talk_blocks > 0, "adaptation held during double-talk: {:?}", stats.aec);
    assert_eq!(stats.aec.delay_changes, 0, "the bulk delay never moved: {:?}", stats.aec);
    assert_eq!(h.frontend.last_aec_report().unwrap().delay_samples, Some(60 * 48));
    assert!(h.revokes().is_empty());
    // The echo path is an exact delay/gain, so the held filter cancels the
    // echo exactly: every double-talk frame is exactly the resampled near-end.
    let near: Vec<f32> = (0..80 * 480).map(|i| near_signal(i)).collect();
    let mut res = af::resample::SincResampler::new(48_000, 24_000);
    let mut expected = Vec::new();
    res.push(&near, &mut expected);
    let warm_frames = h.frontend.warmup_ns() / MS / 20;
    let frames = h.frames();
    for (k, f) in frames.iter().enumerate().skip(5) {
        let m0 = (warm_frames + k as u64) * 480;
        for j in 0..480 {
            let want = (expected[(m0 + j as u64) as usize].clamp(-1.0, 1.0) * 32767.0).round() as i32;
            assert!((f.pcm[j] as i32 - want).abs() <= 2, "frame {k} sample {j}: {} vs {want}", f.pcm[j]);
        }
    }
}
