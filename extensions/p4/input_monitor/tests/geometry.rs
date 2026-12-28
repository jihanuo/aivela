use input_monitor::*;

fn mon(id: MonitorId, left: i32, top: i32, right: i32, bottom: i32, dpi: u32) -> Monitor {
    Monitor {
        id,
        rect_px: RectPx::new(left, top, right, bottom),
        work_px: RectPx::new(left, top, right, bottom - 40_i32.min(bottom - top)),
        dpi_x: dpi,
        dpi_y: dpi,
        rotation: Rotation::Deg0,
    }
}

fn roundtrip_assert(topo: &Topology, m: &Monitor) {
    let mut checked = 0;
    let mut max_err = 0i64;
    let xs = [m.rect_px.left, m.rect_px.left + 1, (m.rect_px.left + m.rect_px.right) / 2, m.rect_px.right - 2, m.rect_px.right - 1];
    let ys = [m.rect_px.top, m.rect_px.top + 1, (m.rect_px.top + m.rect_px.bottom) / 2, m.rect_px.bottom - 2, m.rect_px.bottom - 1];
    for &x in &xs {
        for &y in &ys {
            let dip = topo.to_local_dip((x, y), m.id, topo.epoch).expect("in monitor -> dip");
            let back = topo.to_desktop_px(dip, m.id, topo.epoch).expect("dip -> px");
            let ex = (back.x as i64 - x as i64).abs();
            let ey = (back.y as i64 - y as i64).abs();
            assert!(ex <= 1 && ey <= 1, "monitor {} px ({x},{y}) -> ({},{}) -> ({},{})", m.id, dip.x, dip.y, back.x, back.y);
            max_err = max_err.max(ex).max(ey);
            checked += 1;
        }
    }
    assert!(checked >= 25);
    let _ = max_err;
}

#[test]
fn dpi_100_125_150_200_roundtrip_within_one_pixel() {
    for &dpi in &[96u32, 120, 144, 192] {
        let m = mon(1, 0, 0, 1920, 1080, dpi);
        let topo = Topology::new(1, vec![m]).unwrap();
        roundtrip_assert(&topo, &m);
        // Exhaustive small sweep across the full width and height at strides.
        for x in (0..1920).step_by(37) {
            for y in (0..1080).step_by(41) {
                let dip = topo.to_local_dip((x, y), 1, 1).unwrap();
                let back = topo.to_desktop_px(dip, 1, 1).unwrap();
                assert!((back.x - x).abs() <= 1 && (back.y - y).abs() <= 1);
            }
        }
    }
}

#[test]
fn exact_dip_formula_and_single_final_rounding() {
    // 150% scaling: 144 DPI; 144 px is exactly 96 DIP.
    let topo = Topology::new(1, vec![mon(1, 0, 0, 1920, 1080, 144)]).unwrap();
    let d = topo.to_local_dip((144, 0), 1, 1).unwrap();
    assert_eq!(d, PointDip::new(96.0, 0.0));
    let d1 = topo.to_local_dip((1, 1), 1, 1).unwrap();
    assert!((d1.x - 96.0 / 144.0).abs() < 1e-12);
    let b = topo.to_desktop_px(PointDip::new(96.0, 0.0), 1, 1).unwrap();
    assert_eq!(b, PointPx::new(144, 0));
    // One final rounding: 0.5 DIP at 144 DPI is 0.75 px.
    let b2 = topo.to_desktop_px(PointDip::new(0.5, 0.0), 1, 1).unwrap();
    assert_eq!(b2.x, 1);

    // 200% scaling: 192 DPI; 1 px = 0.5 DIP.
    let topo2 = Topology::new(1, vec![mon(1, 0, 0, 3840, 2160, 192)]).unwrap();
    let d2 = topo2.to_local_dip((1, 1), 1, 1).unwrap();
    assert_eq!(d2, PointDip::new(0.5, 0.5));
    assert_eq!(topo2.to_desktop_px(d2, 1, 1).unwrap(), PointPx::new(1, 1));
}

#[test]
fn negative_origin_portrait_and_mixed_dpi_roundtrip() {
    let m1 = Monitor {
        id: 1,
        rect_px: RectPx::new(-1920, 0, 0, 1080),
        work_px: RectPx::new(-1920, 0, 0, 1040),
        dpi_x: 96,
        dpi_y: 96,
        rotation: Rotation::Deg0,
    };
    let m2 = Monitor {
        id: 2,
        rect_px: RectPx::new(0, -200, 2560, 1240),
        work_px: RectPx::new(0, -200, 2560, 1200),
        dpi_x: 144,
        dpi_y: 144,
        rotation: Rotation::Deg0,
    };
    let m3 = Monitor {
        id: 3,
        rect_px: RectPx::new(2560, 0, 3640, 1920),
        work_px: RectPx::new(2560, 0, 3640, 1880),
        dpi_x: 120,
        dpi_y: 120,
        rotation: Rotation::Deg90,
    };
    let topo = Topology::new(7, vec![m1, m2, m3]).unwrap();
    roundtrip_assert(&topo, &m1);
    roundtrip_assert(&topo, &m2);
    roundtrip_assert(&topo, &m3);
    // Signed virtual desktop: negative left/top map to non-negative local DIP.
    let d = topo.to_local_dip((-1920, 0), 1, 7).unwrap();
    assert_eq!(d, PointDip::new(0.0, 0.0));
    let d = topo.to_local_dip((-1, 1079), 1, 7).unwrap();
    assert!(d.x > 0.0 && d.y > 0.0);
    // Negative origin at 150%: one final rounding keeps exact pixels.
    for x in -1..400 {
        for y in -200..120 {
            if !m2.rect_px.contains((x, y)) {
                continue;
            }
            let dip = topo.to_local_dip((x, y), 2, 7).unwrap();
            let back = topo.to_desktop_px(dip, 2, 7).unwrap();
            assert_eq!(back, PointPx::new(x, y));
        }
    }
}

#[test]
fn half_open_boundaries_and_gaps_are_rejected_not_clamped() {
    let topo = Topology::new(
        1,
        vec![
            Monitor {
                id: 1,
                rect_px: RectPx::new(0, 0, 100, 100),
                work_px: RectPx::new(0, 0, 100, 100),
                dpi_x: 96,
                dpi_y: 96,
                rotation: Rotation::Deg0,
            },
            Monitor {
                id: 2,
                rect_px: RectPx::new(200, 0, 300, 100),
                work_px: RectPx::new(200, 0, 300, 100),
                dpi_x: 96,
                dpi_y: 96,
                rotation: Rotation::Deg0,
            },
        ],
    )
    .unwrap();
    assert_eq!(topo.to_local_dip((0, 0), 1, 1).unwrap(), PointDip::new(0.0, 0.0));
    assert_eq!(topo.to_local_dip((99, 99), 1, 1).unwrap(), PointDip::new(99.0, 99.0));
    // right/bottom are exclusive.
    assert_eq!(topo.to_local_dip((100, 0), 1, 1), Err(GeometryError::NotOnMonitor { monitor_id: 1 }));
    assert_eq!(topo.to_local_dip((0, 100), 1, 1), Err(GeometryError::NotOnMonitor { monitor_id: 1 }));
    // A pixel on monitor 2 requested for monitor 1 is an error.
    assert_eq!(topo.to_local_dip((200, 0), 1, 1), Err(GeometryError::NotOnMonitor { monitor_id: 1 }));
    // Gap between the two monitors: no nearest-screen clamp.
    assert_eq!(topo.monitor_at((100, 50), 1), Err(GeometryError::OutsideTopology));
    assert_eq!(topo.monitor_at((150, 50), 1), Err(GeometryError::OutsideTopology));
    assert_eq!(topo.monitor_at((300, 50), 1), Err(GeometryError::OutsideTopology));
    assert_eq!(topo.to_local_dip_at((150, 50), 1), Err(GeometryError::OutsideTopology));
    // Outside vertically as well.
    assert_eq!(topo.monitor_at((50, -1), 1), Err(GeometryError::OutsideTopology));
    assert_eq!(topo.monitor_at((50, 100), 1), Err(GeometryError::OutsideTopology));
}

#[test]
fn local_dip_outside_monitor_or_non_finite_is_an_error() {
    let topo = Topology::new(1, vec![mon(1, -100, -50, 900, 1030, 144)]).unwrap();
    // Width DIP = 1000 * 96 / 144 = 666.666..., height DIP = 1080*96/144 = 720.
    let w_dip = 1000.0 * 96.0 / 144.0;
    let h_dip = 1080.0 * 96.0 / 144.0;
    assert_eq!(
        topo.to_desktop_px(PointDip::new(w_dip, 0.0), 1, 1),
        Err(GeometryError::LocalDipOutOfBounds { monitor_id: 1 })
    );
    assert_eq!(
        topo.to_desktop_px(PointDip::new(0.0, h_dip), 1, 1),
        Err(GeometryError::LocalDipOutOfBounds { monitor_id: 1 })
    );
    assert_eq!(
        topo.to_desktop_px(PointDip::new(-0.1, 0.0), 1, 1),
        Err(GeometryError::LocalDipOutOfBounds { monitor_id: 1 })
    );
    assert_eq!(topo.to_desktop_px(PointDip::new(f64::NAN, 0.0), 1, 1), Err(GeometryError::NonFiniteDip));
    assert_eq!(topo.to_desktop_px(PointDip::new(f64::INFINITY, 0.0), 1, 1), Err(GeometryError::NonFiniteDip));
    // Last valid pixel round-trips.
    let d = topo.to_local_dip((899, 1029), 1, 1).unwrap();
    assert_eq!(topo.to_desktop_px(d, 1, 1).unwrap(), PointPx::new(899, 1029));
}

#[test]
fn cross_screen_target_selects_monitor_by_specified_anchor() {
    let a = Monitor {
        id: 10,
        rect_px: RectPx::new(0, 0, 1000, 1000),
        work_px: RectPx::new(0, 0, 1000, 1000),
        dpi_x: 96,
        dpi_y: 96,
        rotation: Rotation::Deg0,
    };
    let b = Monitor {
        id: 20,
        rect_px: RectPx::new(1000, 0, 2000, 1000),
        work_px: RectPx::new(1000, 0, 2000, 1000),
        dpi_x: 144,
        dpi_y: 144,
        rotation: Rotation::Deg0,
    };
    let topo = Topology::new(2, vec![a, b]).unwrap();
    let spanning = RectPx::new(900, 100, 1200, 300);

    assert_eq!(topo.anchor_px(spanning, Anchor::TopLeft, 2).unwrap(), (900, 100));
    assert_eq!(topo.anchor_px(spanning, Anchor::TopRight, 2).unwrap(), (1199, 100));
    assert_eq!(topo.anchor_px(spanning, Anchor::BottomLeft, 2).unwrap(), (900, 299));
    assert_eq!(topo.anchor_px(spanning, Anchor::BottomRight, 2).unwrap(), (1199, 299));
    assert_eq!(topo.anchor_px(spanning, Anchor::Center, 2).unwrap(), (1049, 199));

    assert_eq!(topo.select_monitor_for_anchor(spanning, Anchor::TopLeft, 2).unwrap(), 10);
    assert_eq!(topo.select_monitor_for_anchor(spanning, Anchor::TopRight, 2).unwrap(), 20);
    assert_eq!(topo.select_monitor_for_anchor(spanning, Anchor::BottomLeft, 2).unwrap(), 10);
    assert_eq!(topo.select_monitor_for_anchor(spanning, Anchor::Center, 2).unwrap(), 20);

    // Convert using the anchor-selected monitor (origin + DPI of that screen).
    let sel = topo.select_monitor_for_anchor(spanning, Anchor::TopRight, 2).unwrap();
    assert_eq!(sel, 20);
    assert_eq!(
        topo.to_desktop_px_for_target(PointDip::new(0.0, 0.0), spanning, Anchor::TopRight, 2).unwrap(),
        PointPx::new(1000, 0)
    );
    assert_eq!(
        topo.to_desktop_px_for_target(PointDip::new(0.0, 0.0), spanning, Anchor::TopLeft, 2).unwrap(),
        PointPx::new(0, 0)
    );
    // Half-open boundary: a rect ending at 1000 has its right anchor (999) on A.
    let ending_at_boundary = RectPx::new(900, 0, 1000, 100);
    assert_eq!(topo.select_monitor_for_anchor(ending_at_boundary, Anchor::TopRight, 2).unwrap(), 10);
    // A rect starting exactly at 1000 has its left anchor on B (left inclusive).
    let starting_at_boundary = RectPx::new(1000, 0, 1100, 100);
    assert_eq!(topo.select_monitor_for_anchor(starting_at_boundary, Anchor::TopLeft, 2).unwrap(), 20);
    // Empty target rect is rejected.
    assert_eq!(
        topo.select_monitor_for_anchor(RectPx::new(900, 0, 900, 100), Anchor::TopLeft, 2),
        Err(GeometryError::EmptyRect)
    );
}

#[test]
fn cross_screen_anchor_in_gap_is_rejected() {
    let topo = Topology::new(
        1,
        vec![
            Monitor {
                id: 1,
                rect_px: RectPx::new(0, 0, 100, 100),
                work_px: RectPx::new(0, 0, 100, 100),
                dpi_x: 96,
                dpi_y: 96,
                rotation: Rotation::Deg0,
            },
            Monitor {
                id: 2,
                rect_px: RectPx::new(200, 0, 300, 100),
                work_px: RectPx::new(200, 0, 300, 100),
                dpi_x: 96,
                dpi_y: 96,
                rotation: Rotation::Deg0,
            },
        ],
    )
    .unwrap();
    // Rect spanning the gap with center anchor in the gap.
    let spanning_gap = RectPx::new(50, 10, 250, 50);
    assert_eq!(
        topo.select_monitor_for_anchor(spanning_gap, Anchor::Center, 1),
        Err(GeometryError::OutsideTopology)
    );
    // TopLeft is on monitor 1, so that anchor still works.
    assert_eq!(topo.select_monitor_for_anchor(spanning_gap, Anchor::TopLeft, 1).unwrap(), 1);
    // TopRight (249) is on monitor 2.
    assert_eq!(topo.select_monitor_for_anchor(spanning_gap, Anchor::TopRight, 1).unwrap(), 2);
}

#[test]
fn zoom_or_scale_change_bumps_epoch_and_invalidates_old_anchors() {
    let store = TopologyStore::new();
    assert_eq!(store.to_local_dip((0, 0), 1, 1), Err(GeometryError::NotInstalled));
    assert_eq!(store.install(0, vec![mon(1, 0, 0, 1920, 1080, 96)]).unwrap(), 0);
    assert_eq!(store.to_local_dip((144, 0), 1, 0).unwrap(), PointDip::new(144.0, 0.0));
    assert!(store.is_anchor_valid(1, 0));

    // Same epoch cannot be reinstalled.
    assert_eq!(
        store.install(0, vec![mon(1, 0, 0, 1920, 1080, 96)]),
        Err(GeometryError::EpochNotNewer { new: 0, current: 0 })
    );

    // Display zoom changes 100% -> 150%: new epoch, same pixels map differently.
    assert_eq!(store.install(1, vec![mon(1, 0, 0, 1920, 1080, 144)]).unwrap(), 1);
    assert_eq!(store.to_local_dip((144, 0), 1, 1).unwrap(), PointDip::new(96.0, 0.0));
    assert!(store.is_anchor_valid(1, 1));
    // Old anchor / stale epoch is rejected, never silently remapped.
    assert!(!store.is_anchor_valid(1, 0));
    assert_eq!(
        store.to_local_dip((144, 0), 1, 0),
        Err(GeometryError::EpochMismatch {
            requested: 0,
            current: 1
        })
    );
    assert_eq!(store.epoch(), Some(1));

    // Direct topology also rejects stale epoch and non-increasing install.
    let topo = Topology::new(2, vec![mon(1, 0, 0, 1920, 1080, 192)]).unwrap();
    assert_eq!(
        topo.to_local_dip((192, 0), 1, 1),
        Err(GeometryError::EpochMismatch {
            requested: 1,
            current: 2
        })
    );
    assert_eq!(
        store.install_topology(topo.clone()),
        Ok(2)
    );
    assert_eq!(topo.to_local_dip((192, 0), 1, 2).unwrap(), PointDip::new(96.0, 0.0));
    // Snapshot matches installed epoch.
    assert_eq!(store.snapshot().unwrap(), topo);
}

#[test]
fn invalid_topologies_are_rejected() {
    assert_eq!(
        Topology::new(1, vec![]),
        Err(GeometryError::InvalidTopology { reason: "no monitors" })
    );
    // Empty rect.
    let bad_rect = Monitor {
        id: 1,
        rect_px: RectPx::new(0, 0, 0, 100),
        work_px: RectPx::new(0, 0, 0, 100),
        dpi_x: 96,
        dpi_y: 96,
        rotation: Rotation::Deg0,
    };
    assert!(matches!(Topology::new(1, vec![bad_rect]), Err(GeometryError::InvalidMonitor { id: 1, .. })));
    // Zero / absurd DPI.
    for dpi in [0u32, 47, 961] {
        assert!(matches!(
            Topology::new(1, vec![mon(1, 0, 0, 100, 100, dpi)]),
            Err(GeometryError::InvalidMonitor { id: 1, reason: "dpi out of supported range" })
        ));
        let mut m = mon(1, 0, 0, 100, 100, 96);
        m.dpi_x = dpi;
        assert!(matches!(Topology::new(1, vec![m]), Err(GeometryError::InvalidMonitor { id: 1, .. })));
    }
    // Duplicate id.
    assert!(matches!(
        Topology::new(1, vec![mon(1, 0, 0, 100, 100, 96), mon(1, 200, 0, 300, 100, 96)]),
        Err(GeometryError::InvalidMonitor { id: 1, reason: "duplicate monitor id" })
    ));
    // Overlapping rectangles.
    assert!(matches!(
        Topology::new(1, vec![mon(1, 0, 0, 100, 100, 96), mon(2, 50, 50, 150, 150, 96)]),
        Err(GeometryError::InvalidMonitor { id: 2, reason: "monitor rectangles overlap" })
    ));
    // Touching edges do not overlap.
    assert!(Topology::new(1, vec![mon(1, 0, 0, 100, 100, 96), mon(2, 100, 0, 200, 100, 96)]).is_ok());
    // Work area outside rect.
    let mut bad_work = mon(1, 0, 0, 100, 100, 96);
    bad_work.work_px = RectPx::new(0, 0, 120, 100);
    assert!(matches!(
        Topology::new(1, vec![bad_work]),
        Err(GeometryError::InvalidMonitor { id: 1, reason: "work area is outside the monitor" })
    ));
    // Rotation conversion.
    assert_eq!(Rotation::from_degrees(90), Some(Rotation::Deg90));
    assert_eq!(Rotation::from_degrees(45), None);
    assert_eq!(Rotation::Deg270.degrees(), 270);
}

#[test]
fn topology_digest_tracks_layout_changes_without_exposing_rects() {
    let t1 = Topology::new(1, vec![mon(1, 0, 0, 1920, 1080, 96)]).unwrap();
    let t2 = Topology::new(2, vec![mon(1, 0, 0, 1920, 1080, 120)]).unwrap();
    let t3 = Topology::new(3, vec![mon(1, 0, 0, 1920, 1080, 96)]).unwrap();
    assert_ne!(t1.digest(), t2.digest());
    assert_eq!(t1.digest(), t3.digest());
}

#[test]
fn invalidate_bumps_epoch_keeping_layout_for_session_changes() {
    let store = TopologyStore::new();
    assert_eq!(store.invalidate(), Err(GeometryError::NotInstalled));
    store.install(1, vec![mon(1, 0, 0, 1920, 1080, 144)]).unwrap();
    let new_epoch = store.invalidate().unwrap();
    assert_eq!(new_epoch, 2);
    let snap = store.snapshot().unwrap();
    assert_eq!(snap.epoch, 2);
    assert_eq!(snap.monitors[0].dpi_x, 144);
    assert!(store.is_anchor_valid(1, 2));
    assert!(!store.is_anchor_valid(1, 1));
    assert!(matches!(
        store.to_desktop_px(PointDip::new(10.0, 10.0), 1, 1),
        Err(GeometryError::EpochMismatch { requested: 1, current: 2 })
    ));
}
