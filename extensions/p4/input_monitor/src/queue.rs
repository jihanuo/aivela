//! Bounded input queue and non-blocking hook callback.
//!
//! * Moves coalesce into the pending move at the tail; the coalesced event
//!   keeps the first valid move timestamp (and sequence), updating the point.
//! * Button down/up, wheel, Esc, hook-lost and topology changes are critical:
//!   they are never silently dropped. If the queue is at capacity the oldest
//!   pending move is evicted to make room; if even the hard bound (capacity +
//!   [`OVERFLOW_HEADROOM`]) is reached the critical event is counted and lost
//!   only with the overflow latch set — never silently.
//! * Saturation immediately latches [`InputQueue::overflowed`] (an atomic
//!   readable without locking) and queues an independent `Overflow` event.
//! * The hook callback only timestamps with a monotonic clock, updates atomic
//!   state (key bits, counters), and calls `try_push`; it never blocks on a
//!   lock, I/O, Python, WebView or another thread.

use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Instant;

use crate::classify::{
    classify, InputSample, InputSource, KeyBits, Modifiers, OwnDispatchLog, RawInput, RawKind, SampleKind,
};

/// Nominal capacity is the threshold for saturation and overflow latching.
pub const MIN_CAPACITY: usize = 4;
pub const MAX_CAPACITY: usize = 1 << 20;
/// Extra slots allowed past nominal capacity so critical events and the
/// independent `Overflow` marker can still be stored while saturation is
/// being handled. The hard bound is `capacity + OVERFLOW_HEADROOM`.
pub const OVERFLOW_HEADROOM: usize = 8;

/// Monotonic local clock in nanoseconds. Never uses wall-clock time.
#[derive(Debug, Clone)]
pub struct MonoClock {
    origin: Instant,
}

impl MonoClock {
    pub fn new() -> Self {
        MonoClock {
            origin: Instant::now(),
        }
    }

    pub fn now_ns(&self) -> u64 {
        self.origin.elapsed().as_nanos().min(u64::MAX as u128) as u64
    }
}

impl Default for MonoClock {
    fn default() -> Self {
        Self::new()
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PushOutcome {
    Queued,
    Merged,
    /// Critical queued while the queue was at nominal capacity; the oldest
    /// move was evicted and an `Overflow` marker latched.
    EvictedMoveOverflow,
    /// Non-critical move dropped because the queue was saturated; an
    /// `Overflow` marker was latched (not silent).
    DroppedMoveOverflow,
    /// Critical queued past nominal capacity (not a move eviction), overflow
    /// latched.
    QueuedOverflow,
    /// Hard bound reached; the critical event could not be stored, but the
    /// overflow latch and counter were set (never silent).
    DroppedCriticalOverflow,
    /// Callback could not take the queue lock (never blocks); overflow latch
    /// set and reported.
    BusyOverflow,
    Closed,
}

impl PushOutcome {
    pub fn overflowed(self) -> bool {
        matches!(
            self,
            PushOutcome::EvictedMoveOverflow
                | PushOutcome::DroppedMoveOverflow
                | PushOutcome::QueuedOverflow
                | PushOutcome::DroppedCriticalOverflow
                | PushOutcome::BusyOverflow
        )
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct QueueStats {
    pub pending: usize,
    pub capacity: usize,
    pub hard_limit: usize,
    pub overflowed: bool,
    pub overflow_count: u64,
    pub dropped_moves: u64,
    pub evicted_moves: u64,
    pub coalesced_moves: u64,
    pub dropped_critical: u64,
    pub non_monotonic: u64,
    pub last_t_ns: u64,
}

#[derive(Debug)]
struct QueueState {
    items: VecDeque<InputSample>,
    overflow_markers_pending: u64,
    dropped_moves: u64,
    evicted_moves: u64,
    coalesced_moves: u64,
    dropped_critical: u64,
    non_monotonic: u64,
    had_event: bool,
    last_t_ns: u64,
    overflow_count: u64,
}

#[derive(Debug)]
pub struct InputQueue {
    capacity: usize,
    hard_limit: usize,
    state: Mutex<QueueState>,
    overflow_flag: AtomicBool,
    overflow_count_atomic: AtomicU64,
    busy_overflows: AtomicU64,
    next_seq: AtomicU64,
    closed: AtomicBool,
}

impl InputQueue {
    pub fn new(capacity: usize) -> Self {
        let capacity = capacity.clamp(MIN_CAPACITY, MAX_CAPACITY);
        let hard_limit = capacity + OVERFLOW_HEADROOM;
        InputQueue {
            capacity,
            hard_limit,
            state: Mutex::new(QueueState {
                items: VecDeque::new(),
                overflow_markers_pending: 0,
                dropped_moves: 0,
                evicted_moves: 0,
                coalesced_moves: 0,
                dropped_critical: 0,
                non_monotonic: 0,
                had_event: false,
                last_t_ns: 0,
                overflow_count: 0,
            }),
            overflow_flag: AtomicBool::new(false),
            overflow_count_atomic: AtomicU64::new(0),
            busy_overflows: AtomicU64::new(0),
            next_seq: AtomicU64::new(0),
            closed: AtomicBool::new(false),
        }
    }

    pub fn capacity(&self) -> usize {
        self.capacity
    }

    pub fn hard_limit(&self) -> usize {
        self.hard_limit
    }

    /// Monotonic sample sequence, starting at 1.
    pub fn next_seq(&self) -> u64 {
        self.next_seq.fetch_add(1, Ordering::SeqCst) + 1
    }

    pub fn close(&self) {
        self.closed.store(true, Ordering::SeqCst);
    }

    pub fn is_closed(&self) -> bool {
        self.closed.load(Ordering::SeqCst)
    }

    /// Immediate, lock-free saturation signal.
    pub fn overflowed(&self) -> bool {
        self.overflow_flag.load(Ordering::SeqCst)
    }

    /// Cumulative saturation counter (never reset).
    pub fn overflow_count(&self) -> u64 {
        self.overflow_count_atomic.load(Ordering::SeqCst)
    }

    pub fn len(&self) -> usize {
        match self.state.lock() {
            Ok(g) => g.items.len(),
            Err(p) => p.into_inner().items.len(),
        }
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub fn stats(&self) -> QueueStats {
        let st = match self.state.lock() {
            Ok(g) => g,
            Err(p) => p.into_inner(),
        };
        QueueStats {
            pending: st.items.len(),
            capacity: self.capacity,
            hard_limit: self.hard_limit,
            overflowed: self.overflow_flag.load(Ordering::SeqCst),
            overflow_count: st.overflow_count,
            dropped_moves: st.dropped_moves,
            evicted_moves: st.evicted_moves,
            coalesced_moves: st.coalesced_moves,
            dropped_critical: st.dropped_critical,
            non_monotonic: st.non_monotonic,
            last_t_ns: st.last_t_ns,
        }
    }

    /// Enqueue (may wait for the mutex; used by the consumer/tests).
    pub fn push(&self, sample: InputSample) -> PushOutcome {
        if self.closed.load(Ordering::SeqCst) {
            return PushOutcome::Closed;
        }
        let mut st = match self.state.lock() {
            Ok(g) => g,
            Err(p) => p.into_inner(),
        };
        self.push_locked(&mut st, sample)
    }

    /// Non-blocking enqueue for the hook callback. If the queue lock is held
    /// by the consumer the callback never waits: it latches the overflow
    /// signal and returns [`PushOutcome::BusyOverflow`].
    pub fn try_push(&self, sample: InputSample) -> PushOutcome {
        if self.closed.load(Ordering::SeqCst) {
            return PushOutcome::Closed;
        }
        let mut st = match self.state.try_lock() {
            Ok(g) => g,
            Err(std::sync::TryLockError::WouldBlock) => {
                self.busy_overflows.fetch_add(1, Ordering::SeqCst);
                self.overflow_count_atomic.fetch_add(1, Ordering::SeqCst);
                self.overflow_flag.store(true, Ordering::SeqCst);
                return PushOutcome::BusyOverflow;
            }
            Err(std::sync::TryLockError::Poisoned(p)) => p.into_inner(),
        };
        self.push_locked(&mut st, sample)
    }

    /// Take everything pending in order (including any `Overflow` markers).
    /// Resets the immediate overflow flag; the cumulative counter remains.
    pub fn drain(&self) -> Vec<InputSample> {
        let mut st = match self.state.lock() {
            Ok(g) => g,
            Err(p) => p.into_inner(),
        };
        let mut out: Vec<InputSample> = st.items.drain(..).collect();
        st.overflow_markers_pending = 0;
        self.overflow_flag.store(false, Ordering::SeqCst);
        let busy = self.busy_overflows.swap(0, Ordering::SeqCst);
        for _ in 0..busy {
            let t_ns = st.last_t_ns;
            let seq = self.next_seq();
            out.push(overflow_sample(seq, t_ns, epoch_of_last(&out)));
        }
        out
    }

    fn push_locked(&self, st: &mut QueueState, mut sample: InputSample) -> PushOutcome {
        // Monotonic time: a backwards stamp is clamped and counted, never
        // hidden; it also latches overflow because ordering was disturbed.
        let mut non_monotonic = false;
        if st.had_event && sample.t_ns < st.last_t_ns {
            sample.t_ns = st.last_t_ns;
            st.non_monotonic += 1;
            non_monotonic = true;
        } else {
            st.had_event = true;
            st.last_t_ns = sample.t_ns;
        }

        // Explicit overflow samples from a monitor are critical and already
        // the independent signal.
        if sample.kind == SampleKind::Overflow {
            let outcome = self.push_critical(st, sample, non_monotonic);
            return outcome;
        }

        if sample.kind == SampleKind::Move {
            let coalesce = match st.items.back() {
                Some(tail) => {
                    tail.kind == SampleKind::Move
                        && tail.source == sample.source
                        && tail.display_epoch == sample.display_epoch
                }
                None => false,
            };
            if coalesce {
                // Coalesce: keep the first valid timestamp and sequence; the
                // latest position and modifier state win.
                if let Some(tail) = st.items.back_mut() {
                    tail.point_px = sample.point_px;
                    tail.modifiers = sample.modifiers;
                    tail.repeat = sample.repeat;
                }
                st.coalesced_moves += 1;
                if non_monotonic {
                    self.latch(st, sample.t_ns, sample.display_epoch, true);
                    return PushOutcome::QueuedOverflow;
                }
                return PushOutcome::Merged;
            }
            if st.items.len() < self.capacity {
                let t_ns = sample.t_ns;
                let epoch = sample.display_epoch;
                st.items.push_back(sample);
                if non_monotonic {
                    self.latch(st, t_ns, epoch, true);
                    return PushOutcome::QueuedOverflow;
                }
                return PushOutcome::Queued;
            }
            // Saturated: moves are coalescible/non-critical; drop this one but
            // latch an independent overflow marker (visible immediately).
            st.dropped_moves += 1;
            self.latch(st, sample.t_ns, sample.display_epoch, true);
            return PushOutcome::DroppedMoveOverflow;
        }

        self.push_critical(st, sample, non_monotonic)
    }

    fn push_critical(&self, st: &mut QueueState, sample: InputSample, non_monotonic: bool) -> PushOutcome {
        let t_ns = sample.t_ns;
        let epoch = sample.display_epoch;
        let overflow_like = sample.kind == SampleKind::Overflow;
        let mut evicted = false;
        if st.items.len() >= self.capacity {
            if let Some(pos) = st.items.iter().position(|s| s.kind == SampleKind::Move) {
                st.items.remove(pos);
                st.evicted_moves += 1;
                evicted = true;
            }
        }
        if st.items.len() >= self.hard_limit {
            // Hard bound: never silent — count it and latch overflow so the
            // mainline stops; the caller sees a non-Queued outcome.
            st.dropped_critical += 1;
            self.latch_flag_only(st, t_ns, epoch);
            return PushOutcome::DroppedCriticalOverflow;
        }
        st.items.push_back(sample);
        if overflow_like {
            // The queued sample itself is the independent overflow marker.
            st.overflow_markers_pending += 1;
            self.latch_flag_only(st, t_ns, epoch);
        }
        let outcome = if evicted {
            PushOutcome::EvictedMoveOverflow
        } else if st.items.len() > self.capacity || non_monotonic {
            PushOutcome::QueuedOverflow
        } else {
            PushOutcome::Queued
        };
        if outcome.overflowed() && !overflow_like {
            self.latch(st, t_ns, epoch, true);
        }
        outcome
    }

    /// Latch overflow counters/flag and (once per episode) queue an
    /// independent `Overflow` marker.
    fn latch(&self, st: &mut QueueState, t_ns: u64, epoch: u64, insert_marker: bool) -> bool {
        self.latch_flag_only(st, t_ns, epoch);
        if insert_marker && st.overflow_markers_pending == 0 && st.items.len() < self.hard_limit {
            let seq = self.next_seq();
            st.items.push_back(overflow_sample(seq, t_ns, epoch));
            st.overflow_markers_pending += 1;
            true
        } else {
            false
        }
    }

    fn latch_flag_only(&self, st: &mut QueueState, _t_ns: u64, _epoch: u64) {
        st.overflow_count += 1;
        self.overflow_count_atomic.fetch_add(1, Ordering::SeqCst);
        self.overflow_flag.store(true, Ordering::SeqCst);
    }
}

fn overflow_sample(seq: u64, t_ns: u64, display_epoch: u64) -> InputSample {
    InputSample {
        seq,
        t_ns,
        source: InputSource::Unknown,
        kind: SampleKind::Overflow,
        display_epoch,
        point_px: None,
        button: None,
        repeat: false,
        modifiers: Modifiers::default(),
        action_id: None,
    }
}

fn epoch_of_last(items: &[InputSample]) -> u64 {
    items.last().map(|s| s.display_epoch).unwrap_or(0)
}

/// Callback-side ingress: timestamp, update atomic key/counter state, classify
/// and non-blocking enqueue. One instance per installed monitor.
#[derive(Debug)]
pub struct HookSink {
    queue: Arc<InputQueue>,
    own: Arc<OwnDispatchLog>,
    keys: KeyBits,
    last_ns: AtomicU64,
    display_epoch: AtomicU64,
    raw_events: AtomicU64,
    key_events: AtomicU64,
    mouse_events: AtomicU64,
    hooks_lost: AtomicBool,
}

impl HookSink {
    pub fn new(queue: Arc<InputQueue>, own: Arc<OwnDispatchLog>, display_epoch: u64) -> Self {
        HookSink {
            queue,
            own,
            keys: KeyBits::new(),
            last_ns: AtomicU64::new(0),
            display_epoch: AtomicU64::new(display_epoch),
            raw_events: AtomicU64::new(0),
            key_events: AtomicU64::new(0),
            mouse_events: AtomicU64::new(0),
            hooks_lost: AtomicBool::new(false),
        }
    }

    pub fn queue(&self) -> &Arc<InputQueue> {
        &self.queue
    }

    pub fn display_epoch(&self) -> u64 {
        self.display_epoch.load(Ordering::SeqCst)
    }

    pub fn set_display_epoch(&self, epoch: u64) {
        self.display_epoch.store(epoch, Ordering::SeqCst);
    }

    pub fn hooks_lost(&self) -> bool {
        self.hooks_lost.load(Ordering::SeqCst)
    }

    pub fn raw_events(&self) -> u64 {
        self.raw_events.load(Ordering::SeqCst)
    }

    pub fn key_events(&self) -> u64 {
        self.key_events.load(Ordering::SeqCst)
    }

    pub fn mouse_events(&self) -> u64 {
        self.mouse_events.load(Ordering::SeqCst)
    }

    pub fn last_event_ns(&self) -> u64 {
        self.last_ns.load(Ordering::SeqCst)
    }

    pub fn reset_keys(&self) {
        self.keys.clear();
    }

    fn stamp(&self, t_ns: u64) -> u64 {
        let prev = self.last_ns.fetch_max(t_ns, Ordering::SeqCst);
        prev.max(t_ns)
    }

    fn update_keys(&self, kind: &RawKind) -> (bool, Modifiers) {
        match *kind {
            RawKind::KeyDown { vk } => {
                let repeat = self.keys.key_down(vk);
                (repeat, self.keys.modifiers())
            }
            RawKind::KeyUp { vk } => {
                self.keys.key_up(vk);
                (false, self.keys.modifiers())
            }
            _ => (false, self.keys.modifiers()),
        }
    }

    /// Hook callback entry. Meant to be called from the low-level hook thread:
    /// only monotonic timestamping, atomic state updates, pure classification
    /// (with a non-blocking ledger `try_lock`) and a non-blocking enqueue.
    pub fn on_hook(&self, t_ns: u64, kind: RawKind, injected: bool, tag: i64) -> PushOutcome {
        if self.queue.is_closed() {
            return PushOutcome::Closed;
        }
        let t = self.stamp(t_ns);
        let (repeat, modifiers) = self.update_keys(&kind);
        self.raw_events.fetch_add(1, Ordering::SeqCst);
        match kind {
            RawKind::KeyDown { .. } | RawKind::KeyUp { .. } => {
                self.key_events.fetch_add(1, Ordering::SeqCst);
            }
            RawKind::HookLost => {
                self.hooks_lost.store(true, Ordering::SeqCst);
            }
            RawKind::Move { .. } | RawKind::ButtonDown { .. } | RawKind::ButtonUp { .. } | RawKind::Wheel { .. } => {
                self.mouse_events.fetch_add(1, Ordering::SeqCst);
            }
            _ => {}
        }
        let raw = RawInput {
            seq: self.queue.next_seq(),
            t_ns: t,
            kind,
            injected,
            tag,
            repeat,
            modifiers,
            display_epoch: self.display_epoch.load(Ordering::SeqCst),
        };
        let sample = classify(raw, &self.own);
        self.queue.try_push(sample)
    }

    /// Notify that the display topology changed to `new_epoch`: atomically
    /// updates the epoch used by following events and queues a
    /// `TopologyChanged` sample so the mainline invalidates old anchors.
    pub fn on_topology_changed(&self, t_ns: u64, new_epoch: u64) -> PushOutcome {
        self.display_epoch.store(new_epoch, Ordering::SeqCst);
        if self.queue.is_closed() {
            return PushOutcome::Closed;
        }
        let t = self.stamp(t_ns);
        self.raw_events.fetch_add(1, Ordering::SeqCst);
        let sample = InputSample {
            seq: self.queue.next_seq(),
            t_ns: t,
            source: InputSource::Unknown,
            kind: SampleKind::TopologyChanged,
            display_epoch: new_epoch,
            point_px: None,
            button: None,
            repeat: false,
            modifiers: self.keys.modifiers(),
            action_id: None,
        };
        self.queue.try_push(sample)
    }
}