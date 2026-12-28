//! Input provenance classification.
//!
//! Windows low-level hooks report two things the existing client could not
//! keep: the `injected` flag (`LLKHF_INJECTED` / `LLMHF_INJECTED`) and the
//! `dwExtraInfo` tag the agent's own `SendInput` carries. Neither is proof on
//! its own: any process can inject with the injected bit set, and any process
//! can copy the tag constant. The only evidence that an injected event is the
//! host's own is all three together:
//!
//! 1. a trusted in-process dispatch record written by the host before the
//!    `SendInput` call (`OwnDispatchLog`),
//! 2. the OS injected flag on the hook event, and
//! 3. a one-time match of this action (kind, key/button, tag and the short
//!    dispatch window) against that record.
//!
//! A record is consumed at most once, expires after its window and is only
//! matched against an injected event carrying [`EVENT_TAG`]. Anything else
//! that is injected is `ForeignInjected` (foreign tag) or `Unknown` (our tag
//! copied, missing record, mismatched action, expired window). Both are
//! conservative: the mainline must block on them and must never count them as
//! trusted human samples.
//!
//! Events never carry typed characters, clipboard data, window titles or
//! control contents. General keys keep only down/up/repeat and modifier state;
//! Esc is marked separately, and holding it down repeats `EscapeDown` with
//! `repeat = true` and never counts as a second press.

use std::collections::VecDeque;
use std::sync::Mutex;
use std::sync::atomic::{AtomicU64, Ordering};

/// Tag put on every input record the host's `SendInput` posts. Same value as
/// `freefall_client_core::safety::EVENT_TAG` and `clients/windows/src/keys.rs`
/// (`EXTRA_INFO`). Kept here so the standalone package has no shared-crate
/// dependency.
pub const EVENT_TAG: i64 = 0x05C7_D1FE;
/// Virtual-key code of Esc (`VK_ESCAPE`); only used to split `EscapeDown` /
/// `EscapeUp` from general keys, never stored in an emitted sample.
pub const VK_ESCAPE: u32 = 0x1B;
/// Default window between the host recording a dispatch and the hook seeing
/// the injected event. `SendInput` delivery is sub-millisecond; 50 ms absorbs
/// scheduling noise without giving copied tags a useful replay window.
pub const DEFAULT_OWN_WINDOW_NS: u64 = 50_000_000;
/// Upper bound on unconsumed host dispatch records kept in the log.
pub const MAX_PENDING_DISPATCHES: usize = 64;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Button {
    Left,
    Right,
    Middle,
    X1,
    X2,
}

impl Button {
    pub fn as_str(self) -> &'static str {
        match self {
            Button::Left => "left",
            Button::Right => "right",
            Button::Middle => "middle",
            Button::X1 => "x1",
            Button::X2 => "x2",
        }
    }
}

/// Necessary modifier state only (never which character was typed).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Modifiers {
    pub ctrl: bool,
    pub alt: bool,
    pub shift: bool,
    pub win: bool,
}

impl Modifiers {
    pub fn from_bits(bits: u8) -> Self {
        Modifiers {
            ctrl: bits & 1 != 0,
            alt: bits & 2 != 0,
            shift: bits & 4 != 0,
            win: bits & 8 != 0,
        }
    }

    pub fn bits(self) -> u8 {
        (self.ctrl as u8) | (self.alt as u8) << 1 | (self.shift as u8) << 2 | (self.win as u8) << 3
    }

    pub fn any(self) -> bool {
        self.bits() != 0
    }
}

/// Raw event as the hook/monitor reports it, before provenance classification.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RawKind {
    Move { point_px: (i32, i32) },
    ButtonDown { button: Button, point_px: Option<(i32, i32)> },
    ButtonUp { button: Button, point_px: Option<(i32, i32)> },
    Wheel { point_px: Option<(i32, i32)> },
    KeyDown { vk: u32 },
    KeyUp { vk: u32 },
    /// The hook thread died (`GetMessageW == -1`): fail-safe stop signal.
    HookLost,
    /// Display topology changed; the mainline invalidates old anchors.
    TopologyChanged,
    /// The bounded queue saturated.
    Overflow,
}

impl RawKind {
    /// Moves are coalescible; everything else must never be silently dropped.
    pub fn is_critical(&self) -> bool {
        !matches!(self, RawKind::Move { .. })
    }
}

/// One hook event with the fields the existing `UserEvent` lost.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RawInput {
    pub seq: u64,
    /// Local monotonic nanoseconds (never wall-clock).
    pub t_ns: u64,
    pub kind: RawKind,
    /// `LLKHF_INJECTED` / `LLMHF_INJECTED`.
    pub injected: bool,
    /// `dwExtraInfo` (or 0 when the hook did not set it).
    pub tag: i64,
    /// Auto-repeat of a held key (computed from atomic key state in the sink).
    pub repeat: bool,
    pub modifiers: Modifiers,
    pub display_epoch: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum InputSource {
    Physical,
    OwnInjected,
    ForeignInjected,
    Unknown,
}

impl InputSource {
    pub fn as_str(self) -> &'static str {
        match self {
            InputSource::Physical => "physical",
            InputSource::OwnInjected => "own_injected",
            InputSource::ForeignInjected => "foreign_injected",
            InputSource::Unknown => "unknown",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SampleKind {
    Move,
    ButtonDown,
    ButtonUp,
    Wheel,
    KeyDown,
    KeyUp,
    EscapeDown,
    EscapeUp,
    HookLost,
    TopologyChanged,
    Overflow,
}

impl SampleKind {
    pub fn as_str(self) -> &'static str {
        match self {
            SampleKind::Move => "move",
            SampleKind::ButtonDown => "button_down",
            SampleKind::ButtonUp => "button_up",
            SampleKind::Wheel => "wheel",
            SampleKind::KeyDown => "key_down",
            SampleKind::KeyUp => "key_up",
            SampleKind::EscapeDown => "escape_down",
            SampleKind::EscapeUp => "escape_up",
            SampleKind::HookLost => "hook_lost",
            SampleKind::TopologyChanged => "topology_changed",
            SampleKind::Overflow => "overflow",
        }
    }

    pub fn is_key(self) -> bool {
        matches!(
            self,
            SampleKind::KeyDown | SampleKind::KeyUp | SampleKind::EscapeDown | SampleKind::EscapeUp
        )
    }

    pub fn is_critical(self) -> bool {
        self != SampleKind::Move
    }
}

/// Memory event handed to the mainline. Field-equivalent to the C contract:
/// `{seq, t_ns, source, kind, display_epoch, point_px, button, repeat}` plus
/// the necessary modifier bits and the matched host `action_id` (anonymous).
/// `point_px` exists only in memory for local coordinate conversion; it is
/// never written to a P4.1 event.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct InputSample {
    pub seq: u64,
    pub t_ns: u64,
    pub source: InputSource,
    pub kind: SampleKind,
    pub display_epoch: u64,
    pub point_px: Option<(i32, i32)>,
    pub button: Option<Button>,
    pub repeat: bool,
    pub modifiers: Modifiers,
    /// Host action id that matched an `OwnInjected` sample (anonymous).
    pub action_id: Option<u64>,
}

impl InputSample {
    pub fn is_physical(&self) -> bool {
        self.source == InputSource::Physical
    }

    /// Conservative default: only proven own injection is ignored; physical
    /// input, foreign injection and uncertain events go to the mainline.
    pub fn is_trusted_user(&self) -> bool {
        self.source != InputSource::OwnInjected && self.source != InputSource::Unknown
    }
}

/// What the host actually dispatched through `SendInput`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DispatchKind {
    Move,
    ButtonDown(Button),
    ButtonUp(Button),
    Wheel,
    KeyDown { vk: u32 },
    KeyUp { vk: u32 },
}

impl DispatchKind {
    pub fn matches_raw(self, raw: &RawKind) -> bool {
        match (self, raw) {
            (DispatchKind::Move, RawKind::Move { .. }) => true,
            (DispatchKind::ButtonDown(b), RawKind::ButtonDown { button, .. }) => b == *button,
            (DispatchKind::ButtonUp(b), RawKind::ButtonUp { button, .. }) => b == *button,
            (DispatchKind::Wheel, RawKind::Wheel { .. }) => true,
            (DispatchKind::KeyDown { vk }, RawKind::KeyDown { vk: k }) => vk == *k,
            (DispatchKind::KeyUp { vk }, RawKind::KeyUp { vk: k }) => vk == *k,
            _ => false,
        }
    }
}

/// Trusted in-process record written by the host immediately before its
/// `SendInput` call. Only the host code can add records; the hook never does.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct OwnDispatch {
    pub action_id: u64,
    pub t_ns: u64,
    pub kind: DispatchKind,
    pub window_ns: u64,
    /// Expected tag in `dwExtraInfo`; normally [`EVENT_TAG`].
    pub tag: i64,
}

impl OwnDispatch {
    pub fn new(action_id: u64, t_ns: u64, kind: DispatchKind) -> Self {
        OwnDispatch {
            action_id,
            t_ns,
            kind,
            window_ns: DEFAULT_OWN_WINDOW_NS,
            tag: EVENT_TAG,
        }
    }

    pub fn with_window(mut self, window_ns: u64) -> Self {
        self.window_ns = window_ns;
        self
    }
}

#[derive(Debug, Default)]
struct LedgerState {
    pending: VecDeque<OwnDispatch>,
    recorded: u64,
    matched: u64,
    evicted: u64,
    expired: u64,
}

/// Host dispatch ledger. Thread-safe with a very short critical section; the
/// hook callback only ever uses [`OwnDispatchLog::try_match`], which never
/// blocks: if the host is mid-`record`, the event is classified `Unknown`
/// (conservative) rather than stalling the hook.
#[derive(Debug, Default)]
pub struct OwnDispatchLog {
    state: Mutex<LedgerState>,
    matched_count: AtomicU64,
}

impl OwnDispatchLog {
    pub fn new() -> Self {
        Self::default()
    }

    /// Record an action the host is about to inject. Never fails; if the log
    /// is full of stale records the oldest is replaced (counted, never silent
    /// to the host, which can read `evicted()`).
    pub fn record(&self, dispatch: OwnDispatch) {
        let mut st = match self.state.lock() {
            Ok(g) => g,
            Err(p) => p.into_inner(),
        };
        st.recorded += 1;
        if st.pending.len() >= MAX_PENDING_DISPATCHES {
            st.pending.pop_front();
            st.evicted += 1;
        }
        st.pending.push_back(dispatch);
    }

    /// Convenience for the common case: default window, [`EVENT_TAG`].
    pub fn record_auto(&self, action_id: u64, t_ns: u64, kind: DispatchKind) {
        self.record(OwnDispatch::new(action_id, t_ns, kind));
    }

    /// Drop all pending records (lock screen, sign-out, session switch,
    /// hook re-install or explicit stop): old dispatches can never match.
    pub fn clear(&self) {
        let mut st = match self.state.lock() {
            Ok(g) => g,
            Err(p) => p.into_inner(),
        };
        let dropped = st.pending.len() as u64;
        st.pending.clear();
        st.evicted += dropped;
    }

    /// Drop records whose window is older than `now_ns`.
    pub fn prune(&self, now_ns: u64) {
        let mut st = match self.state.lock() {
            Ok(g) => g,
            Err(p) => p.into_inner(),
        };
        prune_locked(&mut st, now_ns);
    }

    pub fn pending(&self) -> usize {
        match self.state.lock() {
            Ok(g) => g.pending.len(),
            Err(p) => p.into_inner().pending.len(),
        }
    }

    pub fn recorded(&self) -> u64 {
        match self.state.lock() {
            Ok(g) => g.recorded,
            Err(p) => p.into_inner().recorded,
        }
    }

    pub fn matched(&self) -> u64 {
        self.matched_count.load(Ordering::SeqCst)
    }

    pub fn evicted(&self) -> u64 {
        match self.state.lock() {
            Ok(g) => g.evicted,
            Err(p) => p.into_inner().evicted,
        }
    }

    pub fn expired(&self) -> u64 {
        match self.state.lock() {
            Ok(g) => g.expired,
            Err(p) => p.into_inner().expired,
        }
    }

    /// One-time match: removes and returns the oldest record whose kind,
    /// tag and dispatch window match this raw event. Uses `try_lock` so a
    /// hook callback can never block on the host; contention yields `None`
    /// (classified `Unknown`, the safe side).
    pub fn try_match(&self, raw: &RawInput) -> Option<OwnDispatch> {
        let Ok(mut st) = self.state.try_lock() else {
            return None;
        };
        let idx = st.pending.iter().position(|d| {
            d.tag == raw.tag
                && d.kind.matches_raw(&raw.kind)
                && raw.t_ns.abs_diff(d.t_ns) <= d.window_ns
        })?;
        let d = st.pending.remove(idx)?;
        st.matched += 1;
        self.matched_count.fetch_add(1, Ordering::SeqCst);
        Some(d)
    }
}

fn prune_locked(st: &mut LedgerState, now_ns: u64) {
    let before = st.pending.len();
    // Keep a record if now is still inside its window (or the clock moved
    // backwards relative to the record).
    st.pending
        .retain(|d| now_ns < d.t_ns.saturating_add(d.window_ns).saturating_add(1));
    st.expired += (before - st.pending.len()) as u64;
}

/// Stateless classification from raw hook fields and the host ledger.
///
/// This is the contract function `classify(raw, own_dispatch) -> InputSample`.
/// The caller supplies `repeat` (see [`Classifier`] and the queue sink for
/// stateful edge detection).
pub fn classify(raw: RawInput, own_dispatch: &OwnDispatchLog) -> InputSample {
    if !matches!(
        raw.kind,
        RawKind::Move { .. }
            | RawKind::ButtonDown { .. }
            | RawKind::ButtonUp { .. }
            | RawKind::Wheel { .. }
            | RawKind::KeyDown { .. }
            | RawKind::KeyUp { .. }
    ) {
        let kind = match raw.kind {
            RawKind::HookLost => SampleKind::HookLost,
            RawKind::TopologyChanged => SampleKind::TopologyChanged,
            RawKind::Overflow => SampleKind::Overflow,
            _ => unreachable!(),
        };
        return InputSample {
            seq: raw.seq,
            t_ns: raw.t_ns,
            source: InputSource::Unknown,
            kind,
            display_epoch: raw.display_epoch,
            point_px: None,
            button: None,
            repeat: false,
            modifiers: raw.modifiers,
            action_id: None,
        };
    }

    let mut action_id = None;
    let source = if !raw.injected {
        // Hardware never carries the injected flag. A host dispatch record
        // that is still pending is not consumed: the real injected event will
        // consume it, and treating this hardware event as user input is the
        // safe side.
        InputSource::Physical
    } else if raw.tag != EVENT_TAG {
        // Injected with another tag: foreign injector, including a host
        // SendInput whose tag went missing.
        InputSource::ForeignInjected
    } else if let Some(d) = own_dispatch.try_match(&raw) {
        action_id = Some(d.action_id);
        InputSource::OwnInjected
    } else {
        // Injected with our tag but no live trusted record: a copied tag, a
        // stale record, a mismatched action or clock contention. Not proven
        // ours; hand it to the mainline conservatively.
        InputSource::Unknown
    };

    let (kind, point_px, button) = match raw.kind {
        RawKind::Move { point_px } => (SampleKind::Move, Some(point_px), None),
        RawKind::ButtonDown { button, point_px } => (SampleKind::ButtonDown, point_px, Some(button)),
        RawKind::ButtonUp { button, point_px } => (SampleKind::ButtonUp, point_px, Some(button)),
        RawKind::Wheel { point_px } => (SampleKind::Wheel, point_px, None),
        RawKind::KeyDown { vk } => (
            if vk == VK_ESCAPE { SampleKind::EscapeDown } else { SampleKind::KeyDown },
            None,
            None,
        ),
        RawKind::KeyUp { vk } => (
            if vk == VK_ESCAPE { SampleKind::EscapeUp } else { SampleKind::KeyUp },
            None,
            None,
        ),
        _ => unreachable!(),
    };
    let repeat = matches!(kind, SampleKind::EscapeDown | SampleKind::KeyDown) && raw.repeat;
    InputSample {
        seq: raw.seq,
        t_ns: raw.t_ns,
        source,
        kind,
        display_epoch: raw.display_epoch,
        point_px,
        button,
        repeat,
        modifiers: raw.modifiers,
        action_id,
    }
}

/// Lock-free atomic key-down bitset for the hook callback. VK codes are 8-bit
/// on Windows (0..=255); anything wider is ignored by repeat tracking.
#[derive(Debug, Default)]
pub struct KeyBits {
    lo: AtomicU64,
    hi: AtomicU64,
}

impl KeyBits {
    pub const fn new() -> Self {
        KeyBits {
            lo: AtomicU64::new(0),
            hi: AtomicU64::new(0),
        }
    }

    /// Mark `vk` down; returns true when it was already down (auto-repeat).
    pub fn key_down(&self, vk: u32) -> bool {
        let Some((atom, mask)) = self.bit(vk) else {
            return false;
        };
        let prev = atom.fetch_or(mask, Ordering::SeqCst);
        prev & mask != 0
    }

    /// Mark `vk` up; returns true when it was down.
    pub fn key_up(&self, vk: u32) -> bool {
        let Some((atom, mask)) = self.bit(vk) else {
            return false;
        };
        let prev = atom.fetch_and(!mask, Ordering::SeqCst);
        prev & mask != 0
    }

    pub fn is_down(&self, vk: u32) -> bool {
        let Some((atom, mask)) = self.bit(vk) else {
            return false;
        };
        atom.load(Ordering::SeqCst) & mask != 0
    }

    fn bit(&self, vk: u32) -> Option<(&AtomicU64, u64)> {
        if vk >= 128 {
            return None;
        }
        let mask = 1u64 << (vk % 64);
        Some((if vk < 64 { &self.lo } else { &self.hi }, mask))
    }

    pub fn clear(&self) {
        self.lo.store(0, Ordering::SeqCst);
        self.hi.store(0, Ordering::SeqCst);
    }

    /// Modifier state derived from the currently held keys.
    pub fn modifiers(&self) -> Modifiers {
        let any = |vks: &[u32]| vks.iter().any(|vk| self.is_down(*vk));
        Modifiers {
            ctrl: any(&[0x11, 0xA2, 0xA3]),
            alt: any(&[0x12, 0xA4, 0xA5]),
            shift: any(&[0x10, 0xA0, 0xA1]),
            win: any(&[0x5B, 0x5C]),
        }
    }
}

/// Esc edge tracker. A held Esc auto-repeats `EscapeDown` with
/// `repeat = true`; only a fresh press after a release counts. Esc decisions
/// (single = takeover, double = stop) stay in the mainline.
#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
pub struct EscTracker {
    down: bool,
    presses: u64,
    repeats: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EscEvent {
    Press,
    RepeatHeld,
    Release,
    None,
}

impl EscTracker {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn observe(&mut self, sample: &InputSample) -> EscEvent {
        match sample.kind {
            SampleKind::EscapeDown => {
                if sample.repeat || self.down {
                    self.repeats += 1;
                    EscEvent::RepeatHeld
                } else {
                    self.down = true;
                    self.presses += 1;
                    EscEvent::Press
                }
            }
            SampleKind::EscapeUp => {
                if self.down {
                    self.down = false;
                    EscEvent::Release
                } else {
                    EscEvent::None
                }
            }
            _ => EscEvent::None,
        }
    }

    pub fn presses(&self) -> u64 {
        self.presses
    }

    pub fn repeats(&self) -> u64 {
        self.repeats
    }

    pub fn held(&self) -> bool {
        self.down
    }

    pub fn reset(&mut self) {
        *self = Self::default();
    }
}

/// Stateful classifier for a stream of raw events: tracks key down/up for
/// auto-repeat and modifier state and counts distinct Esc presses. The host
/// ledger is inside so the host records its dispatches on
/// [`Classifier::own_log`].
#[derive(Debug, Default)]
pub struct Classifier {
    keys: KeyBits,
    esc: EscTracker,
    own: OwnDispatchLog,
}

impl Classifier {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn own_log(&self) -> &OwnDispatchLog {
        &self.own
    }

    pub fn esc(&self) -> &EscTracker {
        &self.esc
    }

    pub fn keys(&self) -> &KeyBits {
        &self.keys
    }

    /// Fill repeat/modifiers from tracked key state and classify.
    pub fn ingest(&mut self, mut raw: RawInput) -> InputSample {
        match raw.kind {
            RawKind::KeyDown { vk } => {
                raw.repeat = self.keys.key_down(vk);
                raw.modifiers = self.keys.modifiers();
            }
            RawKind::KeyUp { vk } => {
                self.keys.key_up(vk);
                raw.repeat = false;
                raw.modifiers = self.keys.modifiers();
            }
            _ => {
                raw.modifiers = self.keys.modifiers();
            }
        }
        let sample = classify(raw, &self.own);
        self.esc.observe(&sample);
        sample
    }

    /// Reset held-key state (lock screen, session switch, hook re-install).
    pub fn reset_keys(&mut self) {
        self.keys.clear();
    }
}