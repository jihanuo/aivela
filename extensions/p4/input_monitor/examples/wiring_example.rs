//! Compiling wiring sketch for the mainline (P4 producer C).
//!
//! The mainline keeps its existing `clients/windows` monitor and
//! `input.takeover` decisions. This example simulates the three call sites
//! the mainline adds:
//!
//!  1. `win/input.rs::send()` records the host dispatch right before
//!     `SendInput` (`OwnDispatchLog::record_auto`);
//!  2. `hooks.rs` / `monitor.rs` fills the missing fields (`injected`, `tag`,
//!     point, vk, monotonic nanoseconds, display epoch) and calls
//!     `HookSink::on_hook`;
//!  3. the session drains `InputQueue`, updates `EscTracker`, emits P4.1
//!     lines (`EventStream`) and maps samples onto the existing decision path
//!     (`OwnInjected` ignored, everything else conservative).
//!
//! It runs offline and installs no hook. See `INTEGRATION.md` for the full
//! list of fields the existing `UserEvent` lost and the lock-screen /
//! session-switch / hotplug notification points.

use std::sync::Arc;

use input_monitor::*;

fn main() {
    // --- mainline-owned state ------------------------------------------------
    let queue = Arc::new(InputQueue::new(512));
    let own = Arc::new(OwnDispatchLog::new());
    let sink = HookSink::new(queue.clone(), own.clone(), 1);
    let mut events = EventStream::new(
        EventMeta::new("wire-example", "monotonic", Level::L1, EventSource::Synthetic)
            .session("s01")
            .capture_epoch(1),
    );

    // --- call site 1: win/input.rs::send() before SendInput ---------------
    let action_id = 101;
    let dispatch_t = 1_000_000_000u64;
    own.record_auto(action_id, dispatch_t, DispatchKind::ButtonDown(Button::Left));

    // --- call site 2: hooks.rs keyboard/mouse -> HookSink::on_hook ---------
    // Injected own click: injected flag + EVENT_TAG + matching host record.
    sink.on_hook(
        dispatch_t + 120_000,
        RawKind::ButtonDown {
            button: Button::Left,
            point_px: Some((640, 360)),
        },
        true,
        EVENT_TAG,
    );
    // A human click: no injected flag -> Physical (takeover).
    sink.on_hook(
        2_000_000_000,
        RawKind::ButtonDown {
            button: Button::Left,
            point_px: Some((700, 400)),
        },
        false,
        0,
    );
    // A foreign injector with its own tag -> ForeignInjected (block).
    sink.on_hook(2_500_000_000, RawKind::KeyDown { vk: 0x41 }, true, 0x1234);

    // --- call site 3: session drain loop ----------------------------------
    let mut esc = EscTracker::new();
    for sample in queue.drain() {
        let decision = match sample.kind {
            SampleKind::TopologyChanged => "invalidate_anchors",
            SampleKind::HookLost => "fail_safe_stop",
            SampleKind::Overflow => "freeze_and_block_until_resume",
            _ => match sample.source {
                InputSource::OwnInjected => "ignore (verified own dispatch)",
                InputSource::Physical => "input.takeover (human input)",
                InputSource::ForeignInjected | InputSource::Unknown => {
                    "block / freeze (conservative; never a human sample)"
                }
            },
        };
        // Mainline keeps Esc twice / freeze / resume; only fresh presses count.
        let esc_event = esc.observe(&sample);
        if esc_event == EscEvent::Press {
            // mainline: kill.on_escape(t) and existing InputArbiter decision
        }
        let rec = events.push_sample(&sample);
        println!("{decision:34} {}", rec.line);
    }
    assert_eq!(esc.presses(), 0);

    // --- coordinate conversion (local only, never emitted) -----------------
    let store = TopologyStore::new();
    store
        .install(
            1,
            vec![Monitor {
                id: 1,
                rect_px: RectPx::new(0, 0, 1920, 1080),
                work_px: RectPx::new(0, 0, 1920, 1040),
                dpi_x: 144,
                dpi_y: 144,
                rotation: Rotation::Deg0,
            }],
        )
        .unwrap();
    let local = store.to_local_dip((700, 400), 1, 1).unwrap();
    let back = store.to_desktop_px(local, 1, 1).unwrap();
    println!("local dip ({:.2},{:.2}) -> desktop px ({},{})", local.x, local.y, back.x, back.y);

    // --- session change: old anchors and pending dispatches are invalid ----
    own.clear();
    let new_epoch = store.invalidate().unwrap();
    sink.on_topology_changed(3_000_000_000, new_epoch);
    assert!(matches!(
        store.to_local_dip((700, 400), 1, 1),
        Err(GeometryError::EpochMismatch { .. })
    ));
    println!("anchors invalidated, new display epoch {new_epoch}");
}