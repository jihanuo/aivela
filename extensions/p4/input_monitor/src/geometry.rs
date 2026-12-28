//! Display topology and signed virtual-desktop DIP <-> physical-pixel
//! conversion.
//!
//! Coordinates are signed physical pixels of the Windows virtual desktop.
//! Rectangles are half-open: left/top inclusive, right/bottom exclusive.
//! Monitor-local DIP is `(px - monitor_origin) * 96 / dpi_on_that_axis`; the
//! reverse multiplies by `dpi / 96`, adds the monitor origin and rounds once
//! at the end. A point in a gap between monitors, on the wrong monitor, in a
//! stale topology or matching no/several monitors is an error — it is never
//! clamped to the nearest screen.
//!
//! Window client-area origin and WebView zoom are the mainline's job; this
//! module never applies them a second time.

use std::fmt;
use std::sync::RwLock;

pub type MonitorId = u32;

/// Signed virtual-desktop physical-pixel rectangle, half-open.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RectPx {
    pub left: i32,
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
}

impl RectPx {
    pub const fn new(left: i32, top: i32, right: i32, bottom: i32) -> Self {
        RectPx {
            left,
            top,
            right,
            bottom,
        }
    }

    pub fn width(&self) -> i64 {
        self.right as i64 - self.left as i64
    }

    pub fn height(&self) -> i64 {
        self.bottom as i64 - self.top as i64
    }

    pub fn is_positive(&self) -> bool {
        self.width() > 0 && self.height() > 0
    }

    /// Left/top inclusive, right/bottom exclusive.
    pub fn contains(&self, point: (i32, i32)) -> bool {
        point.0 >= self.left
            && point.0 < self.right
            && point.1 >= self.top
            && point.1 < self.bottom
    }

    pub fn contains_rect(&self, other: &RectPx) -> bool {
        other.left >= self.left
            && other.top >= self.top
            && other.right <= self.right
            && other.bottom <= self.bottom
    }

    /// True when interiors intersect (shared edges do not overlap).
    pub fn overlaps(&self, other: &RectPx) -> bool {
        self.left < other.right
            && other.left < self.right
            && self.top < other.bottom
            && other.top < self.bottom
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Rotation {
    Deg0,
    Deg90,
    Deg180,
    Deg270,
}

impl Rotation {
    pub fn from_degrees(deg: u32) -> Option<Rotation> {
        match deg {
            0 => Some(Rotation::Deg0),
            90 => Some(Rotation::Deg90),
            180 => Some(Rotation::Deg180),
            270 => Some(Rotation::Deg270),
            _ => None,
        }
    }

    pub fn degrees(self) -> u32 {
        match self {
            Rotation::Deg0 => 0,
            Rotation::Deg90 => 90,
            Rotation::Deg180 => 180,
            Rotation::Deg270 => 270,
        }
    }
}

/// One monitor. `id` is an opaque host-assigned number (never a device path
/// or EDID), `dpi_x`/`dpi_y` are effective DPI along the desktop axes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Monitor {
    pub id: MonitorId,
    pub rect_px: RectPx,
    pub work_px: RectPx,
    pub dpi_x: u32,
    pub dpi_y: u32,
    pub rotation: Rotation,
}

const MIN_DPI: u32 = 48;
const MAX_DPI: u32 = 960;

/// A complete, validated display topology generation.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Topology {
    pub epoch: u64,
    pub monitors: Vec<Monitor>,
}

/// Monitor-local DIP (f64, not rounded) for local use only.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PointDip {
    pub x: f64,
    pub y: f64,
}

impl PointDip {
    pub const fn new(x: f64, y: f64) -> Self {
        PointDip { x, y }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PointPx {
    pub x: i32,
    pub y: i32,
}

impl PointPx {
    pub const fn new(x: i32, y: i32) -> Self {
        PointPx { x, y }
    }
}

/// Which point of a target rectangle selects the screen for a cross-screen
/// target. The anchor is resolved to an actual pixel inside the rectangle
/// (right/bottom use the last included pixel) before matching monitors.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Anchor {
    TopLeft,
    TopRight,
    BottomLeft,
    BottomRight,
    Center,
}

impl Anchor {
    pub fn as_str(self) -> &'static str {
        match self {
            Anchor::TopLeft => "top_left",
            Anchor::TopRight => "top_right",
            Anchor::BottomLeft => "bottom_left",
            Anchor::BottomRight => "bottom_right",
            Anchor::Center => "center",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum GeometryError {
    /// The requested display epoch is not the current topology generation.
    EpochMismatch { requested: u64, current: u64 },
    /// A new topology must have a strictly higher epoch than the stored one.
    EpochNotNewer { new: u64, current: u64 },
    NotInstalled,
    UnknownMonitor { monitor_id: MonitorId },
    InvalidTopology { reason: &'static str },
    InvalidMonitor { id: MonitorId, reason: &'static str },
    EmptyRect,
    /// The pixel is outside every monitor (gap or beyond the desktop).
    OutsideTopology,
    /// The pixel matches more than one monitor (ambiguous layout).
    AmbiguousMonitor,
    /// The pixel is not inside the requested monitor (another screen or gap).
    NotOnMonitor { monitor_id: MonitorId },
    /// The rounded desktop pixel would fall outside the monitor.
    LocalDipOutOfBounds { monitor_id: MonitorId },
    NonFiniteDip,
    Overflow,
}

impl GeometryError {
    pub fn code(&self) -> &'static str {
        match self {
            GeometryError::EpochMismatch { .. } => "epoch_mismatch",
            GeometryError::EpochNotNewer { .. } => "epoch_not_newer",
            GeometryError::NotInstalled => "not_installed",
            GeometryError::UnknownMonitor { .. } => "unknown_monitor",
            GeometryError::InvalidTopology { .. } => "invalid_topology",
            GeometryError::InvalidMonitor { .. } => "invalid_monitor",
            GeometryError::EmptyRect => "empty_rect",
            GeometryError::OutsideTopology => "outside_topology",
            GeometryError::AmbiguousMonitor => "ambiguous_monitor",
            GeometryError::NotOnMonitor { .. } => "not_on_monitor",
            GeometryError::LocalDipOutOfBounds { .. } => "local_dip_out_of_bounds",
            GeometryError::NonFiniteDip => "non_finite_dip",
            GeometryError::Overflow => "overflow",
        }
    }
}

impl fmt::Display for GeometryError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            GeometryError::EpochMismatch { requested, current } => {
                write!(f, "stale display epoch {requested} (current {current})")
            }
            GeometryError::EpochNotNewer { new, current } => {
                write!(f, "display epoch {new} is not newer than {current}")
            }
            GeometryError::NotInstalled => write!(f, "no display topology installed"),
            GeometryError::UnknownMonitor { monitor_id } => write!(f, "unknown monitor {monitor_id}"),
            GeometryError::InvalidTopology { reason } => write!(f, "invalid topology: {reason}"),
            GeometryError::InvalidMonitor { id, reason } => write!(f, "invalid monitor {id}: {reason}"),
            GeometryError::EmptyRect => write!(f, "empty rectangle"),
            GeometryError::OutsideTopology => write!(f, "point is outside every monitor"),
            GeometryError::AmbiguousMonitor => write!(f, "point matches more than one monitor"),
            GeometryError::NotOnMonitor { monitor_id } => {
                write!(f, "point is not inside monitor {monitor_id}")
            }
            GeometryError::LocalDipOutOfBounds { monitor_id } => {
                write!(f, "local DIP maps outside monitor {monitor_id}")
            }
            GeometryError::NonFiniteDip => write!(f, "local DIP is not finite"),
            GeometryError::Overflow => write!(f, "coordinate conversion overflow"),
        }
    }
}

impl std::error::Error for GeometryError {}

impl Topology {
    /// Validate and build a topology generation.
    pub fn new(epoch: u64, monitors: Vec<Monitor>) -> Result<Topology, GeometryError> {
        if monitors.is_empty() {
            return Err(GeometryError::InvalidTopology { reason: "no monitors" });
        }
        for (i, m) in monitors.iter().enumerate() {
            if !m.rect_px.is_positive() {
                return Err(GeometryError::InvalidMonitor {
                    id: m.id,
                    reason: "monitor rectangle is empty",
                });
            }
            if !m.rect_px.contains_rect(&m.work_px) {
                return Err(GeometryError::InvalidMonitor {
                    id: m.id,
                    reason: "work area is outside the monitor",
                });
            }
            if m.work_px.width() < 0 || m.work_px.height() < 0 {
                return Err(GeometryError::InvalidMonitor {
                    id: m.id,
                    reason: "work area is inverted",
                });
            }
            if !(MIN_DPI..=MAX_DPI).contains(&m.dpi_x) || !(MIN_DPI..=MAX_DPI).contains(&m.dpi_y) {
                return Err(GeometryError::InvalidMonitor {
                    id: m.id,
                    reason: "dpi out of supported range",
                });
            }
            if monitors[..i].iter().any(|o| o.id == m.id) {
                return Err(GeometryError::InvalidMonitor {
                    id: m.id,
                    reason: "duplicate monitor id",
                });
            }
            if monitors[..i].iter().any(|o| o.rect_px.overlaps(&m.rect_px)) {
                return Err(GeometryError::InvalidMonitor {
                    id: m.id,
                    reason: "monitor rectangles overlap",
                });
            }
        }
        Ok(Topology { epoch, monitors })
    }

    pub fn monitor(&self, monitor_id: MonitorId, epoch: u64) -> Result<&Monitor, GeometryError> {
        if epoch != self.epoch {
            return Err(GeometryError::EpochMismatch {
                requested: epoch,
                current: self.epoch,
            });
        }
        self.monitors
            .iter()
            .find(|m| m.id == monitor_id)
            .ok_or(GeometryError::UnknownMonitor { monitor_id })
    }

    /// All monitors containing `point_px` (in layout order).
    fn monitors_at(&self, point_px: (i32, i32)) -> Vec<&Monitor> {
        self.monitors
            .iter()
            .filter(|m| m.rect_px.contains(point_px))
            .collect()
    }

    /// Unique monitor containing a desktop pixel. A gap is `OutsideTopology`,
    /// never a nearest-screen guess.
    pub fn monitor_at(&self, point_px: (i32, i32), epoch: u64) -> Result<MonitorId, GeometryError> {
        if epoch != self.epoch {
            return Err(GeometryError::EpochMismatch {
                requested: epoch,
                current: self.epoch,
            });
        }
        let mut hit = self.monitors_at(point_px).into_iter();
        let first = hit.next().ok_or(GeometryError::OutsideTopology)?;
        if hit.next().is_some() {
            return Err(GeometryError::AmbiguousMonitor);
        }
        Ok(first.id)
    }

    pub fn is_anchor_valid(&self, monitor_id: MonitorId, epoch: u64) -> bool {
        epoch == self.epoch && self.monitors.iter().any(|m| m.id == monitor_id)
    }

    /// Desktop physical pixel -> monitor-local DIP.
    pub fn to_local_dip(
        &self,
        point_px: (i32, i32),
        monitor_id: MonitorId,
        epoch: u64,
    ) -> Result<PointDip, GeometryError> {
        let m = self.monitor(monitor_id, epoch)?;
        if !m.rect_px.contains(point_px) {
            return Err(GeometryError::NotOnMonitor { monitor_id });
        }
        let x = (point_px.0 as f64 - m.rect_px.left as f64) * 96.0 / m.dpi_x as f64;
        let y = (point_px.1 as f64 - m.rect_px.top as f64) * 96.0 / m.dpi_y as f64;
        Ok(PointDip { x, y })
    }

    /// Convenience: unique monitor for a pixel, then to monitor-local DIP.
    /// Rejects gaps and ambiguous layouts.
    pub fn to_local_dip_at(
        &self,
        point_px: (i32, i32),
        epoch: u64,
    ) -> Result<(MonitorId, PointDip), GeometryError> {
        let id = self.monitor_at(point_px, epoch)?;
        let dip = self.to_local_dip(point_px, id, epoch)?;
        Ok((id, dip))
    }

    /// Monitor-local DIP -> desktop physical pixel: scale by `dpi / 96`, add
    /// the monitor origin and round exactly once at the end.
    pub fn to_desktop_px(
        &self,
        local_dip: PointDip,
        monitor_id: MonitorId,
        epoch: u64,
    ) -> Result<PointPx, GeometryError> {
        let m = self.monitor(monitor_id, epoch)?;
        if !local_dip.x.is_finite() || !local_dip.y.is_finite() {
            return Err(GeometryError::NonFiniteDip);
        }
        if local_dip.x < 0.0 || local_dip.y < 0.0 {
            return Err(GeometryError::LocalDipOutOfBounds { monitor_id });
        }
        let raw_x = local_dip.x * m.dpi_x as f64 / 96.0 + m.rect_px.left as f64;
        let raw_y = local_dip.y * m.dpi_y as f64 / 96.0 + m.rect_px.top as f64;
        let rx = round_px(raw_x)?;
        let ry = round_px(raw_y)?;
        let point = (rx, ry);
        if !m.rect_px.contains(point) {
            return Err(GeometryError::LocalDipOutOfBounds { monitor_id });
        }
        Ok(PointPx { x: rx, y: ry })
    }

    /// Resolve an anchor of `rect_px` to an included pixel of the rectangle.
    pub fn anchor_px(
        &self,
        rect_px: RectPx,
        anchor: Anchor,
        epoch: u64,
    ) -> Result<(i32, i32), GeometryError> {
        if epoch != self.epoch {
            return Err(GeometryError::EpochMismatch {
                requested: epoch,
                current: self.epoch,
            });
        }
        if !rect_px.is_positive() {
            return Err(GeometryError::EmptyRect);
        }
        let (w, h) = (rect_px.width(), rect_px.height());
        let (x, y) = match anchor {
            Anchor::TopLeft => (rect_px.left, rect_px.top),
            Anchor::TopRight => (rect_px.right - 1, rect_px.top),
            Anchor::BottomLeft => (rect_px.left, rect_px.bottom - 1),
            Anchor::BottomRight => (rect_px.right - 1, rect_px.bottom - 1),
            Anchor::Center => (
                rect_px.left + ((w - 1) / 2) as i32,
                rect_px.top + ((h - 1) / 2) as i32,
            ),
        };
        Ok((x, y))
    }

    /// Pick the unique monitor containing the requested anchor of a target
    /// rectangle. Used for cross-screen targets: the anchor, not a nearest
    /// screen, decides. Gaps and ambiguous anchors are errors.
    pub fn select_monitor_for_anchor(
        &self,
        rect_px: RectPx,
        anchor: Anchor,
        epoch: u64,
    ) -> Result<MonitorId, GeometryError> {
        let p = self.anchor_px(rect_px, anchor, epoch)?;
        self.monitor_at(p, epoch)
    }

    /// Cross-screen local DIP -> desktop pixel: first select the monitor by
    /// the target rectangle's specified anchor, then convert on that monitor.
    pub fn to_desktop_px_for_target(
        &self,
        local_dip: PointDip,
        target_rect_px: RectPx,
        anchor: Anchor,
        epoch: u64,
    ) -> Result<PointPx, GeometryError> {
        let id = self.select_monitor_for_anchor(target_rect_px, anchor, epoch)?;
        self.to_desktop_px(local_dip, id, epoch)
    }

    /// Non-reversible short digest of the layout (monitor ids, rects, work
    /// areas, DPI, rotation) for `display.changed` evidence. Deliberately
    /// excludes raw geometry from the event stream.
    pub fn digest(&self) -> u64 {
        let mut h: u64 = 0xcbf2_9ce4_8422_2325;
        let mut feed = |bytes: &[u8]| {
            for b in bytes {
                h ^= *b as u64;
                h = h.wrapping_mul(0x0000_0100_0000_01b3);
            }
        };
        for m in &self.monitors {
            feed(&m.id.to_le_bytes());
            feed(&m.rect_px.left.to_le_bytes());
            feed(&m.rect_px.top.to_le_bytes());
            feed(&m.rect_px.right.to_le_bytes());
            feed(&m.rect_px.bottom.to_le_bytes());
            feed(&m.work_px.left.to_le_bytes());
            feed(&m.work_px.top.to_le_bytes());
            feed(&m.work_px.right.to_le_bytes());
            feed(&m.work_px.bottom.to_le_bytes());
            feed(&m.dpi_x.to_le_bytes());
            feed(&m.dpi_y.to_le_bytes());
            feed(&m.rotation.degrees().to_le_bytes());
        }
        h
    }
}

/// Round to nearest integer (ties away from zero), checking i32 range.
fn round_px(raw: f64) -> Result<i32, GeometryError> {
    if !raw.is_finite() {
        return Err(GeometryError::NonFiniteDip);
    }
    // f64 exactly represents all i32 except? i32 range is well within f64
    // integer precision; check before cast so we never saturate silently.
    if raw < i32::MIN as f64 || raw > i32::MAX as f64 {
        return Err(GeometryError::Overflow);
    }
    let r = raw.round();
    if r < i32::MIN as f64 || r > i32::MAX as f64 {
        return Err(GeometryError::Overflow);
    }
    Ok(r as i32)
}

/// Thread-safe current topology + epoch gate. Installing a newer topology
/// invalidates every old anchor (epoch no longer matches).
#[derive(Debug, Default)]
pub struct TopologyStore {
    current: RwLock<Option<Topology>>,
}

impl TopologyStore {
    pub fn new() -> Self {
        Self::default()
    }

    /// Validate and install a topology. The epoch must be strictly newer than
    /// the installed one (hotplug, DPI/zoom change, rotation, resolution).
    pub fn install(&self, epoch: u64, monitors: Vec<Monitor>) -> Result<u64, GeometryError> {
        let next = Topology::new(epoch, monitors)?;
        let mut guard = match self.current.write() {
            Ok(g) => g,
            Err(p) => p.into_inner(),
        };
        if let Some(old) = guard.as_ref() {
            if epoch <= old.epoch {
                return Err(GeometryError::EpochNotNewer {
                    new: epoch,
                    current: old.epoch,
                });
            }
        }
        *guard = Some(next);
        Ok(epoch)
    }

    pub fn install_topology(&self, topology: Topology) -> Result<u64, GeometryError> {
        self.install(topology.epoch, topology.monitors)
    }

    /// Invalidate every anchor/point cache without changing the layout:
    /// increments the display epoch and keeps the same monitors. Used by the
    /// mainline on lock screen, sign-out, remote-session switch or hook loss,
    /// where old targets must not be reused after the session resumes.
    pub fn invalidate(&self) -> Result<u64, GeometryError> {
        let mut guard = match self.current.write() {
            Ok(g) => g,
            Err(p) => p.into_inner(),
        };
        let Some(old) = guard.as_ref() else {
            return Err(GeometryError::NotInstalled);
        };
        let next_epoch = old.epoch.checked_add(1).ok_or(GeometryError::Overflow)?;
        let mut next = old.clone();
        next.epoch = next_epoch;
        *guard = Some(next);
        Ok(next_epoch)
    }

    pub fn epoch(&self) -> Option<u64> {
        match self.current.read() {
            Ok(g) => g.as_ref().map(|t| t.epoch),
            Err(p) => p.into_inner().as_ref().map(|t| t.epoch),
        }
    }

    pub fn snapshot(&self) -> Option<Topology> {
        match self.current.read() {
            Ok(g) => g.clone(),
            Err(p) => p.into_inner().clone(),
        }
    }

    fn with_topology<R>(
        &self,
        f: impl FnOnce(&Topology) -> Result<R, GeometryError>,
    ) -> Result<R, GeometryError> {
        let guard = match self.current.read() {
            Ok(g) => g,
            Err(p) => p.into_inner(),
        };
        match guard.as_ref() {
            Some(t) => f(t),
            None => Err(GeometryError::NotInstalled),
        }
    }

    pub fn is_anchor_valid(&self, monitor_id: MonitorId, epoch: u64) -> bool {
        self.with_topology(|t| Ok(t.is_anchor_valid(monitor_id, epoch)))
            .unwrap_or(false)
    }

    pub fn to_local_dip(
        &self,
        point_px: (i32, i32),
        monitor_id: MonitorId,
        epoch: u64,
    ) -> Result<PointDip, GeometryError> {
        self.with_topology(|t| t.to_local_dip(point_px, monitor_id, epoch))
    }

    pub fn to_desktop_px(
        &self,
        local_dip: PointDip,
        monitor_id: MonitorId,
        epoch: u64,
    ) -> Result<PointPx, GeometryError> {
        self.with_topology(|t| t.to_desktop_px(local_dip, monitor_id, epoch))
    }

    pub fn to_desktop_px_for_target(
        &self,
        local_dip: PointDip,
        target_rect_px: RectPx,
        anchor: Anchor,
        epoch: u64,
    ) -> Result<PointPx, GeometryError> {
        self.with_topology(|t| t.to_desktop_px_for_target(local_dip, target_rect_px, anchor, epoch))
    }

    pub fn monitor_at(&self, point_px: (i32, i32), epoch: u64) -> Result<MonitorId, GeometryError> {
        self.with_topology(|t| t.monitor_at(point_px, epoch))
    }
}