//! Bounded single-producer / single-consumer queue.
//!
//! Audio callbacks must never block, allocate or wait: they copy the device
//! buffer into a fixed-capacity slot and return. When every slot is full the
//! push fails, the block is dropped and the drop is counted, so the DSP
//! worker can revoke the stream instead of silently falling behind. The queue
//! never grows: capacity is fixed at construction (rounded up to a power of
//! two) and reported through [`BoundedQueue::len`] and the high-water mark.
//!
//! This is the Vyukov bounded MPMC queue restricted to one producer and one
//! consumer; it is lock-free and allocation-free after construction.

use std::cell::UnsafeCell;
use std::mem::MaybeUninit;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};

struct Slot<T> {
    sequence: AtomicUsize,
    value: UnsafeCell<MaybeUninit<T>>,
}

pub struct BoundedQueue<T> {
    buffer: Box<[Slot<T>]>,
    mask: usize,
    capacity: usize,
    enqueue_pos: AtomicUsize,
    dequeue_pos: AtomicUsize,
    pushed: AtomicU64,
    popped: AtomicU64,
    dropped: AtomicU64,
    high_water: AtomicUsize,
}

unsafe impl<T: Send> Send for BoundedQueue<T> {}
unsafe impl<T: Send> Sync for BoundedQueue<T> {}

impl<T> BoundedQueue<T> {
    /// Capacity is rounded up to a power of two (minimum 2).
    pub fn with_capacity(capacity: usize) -> Self {
        let capacity = capacity.max(2).next_power_of_two();
        let mut buffer = Vec::with_capacity(capacity);
        for i in 0..capacity {
            buffer.push(Slot { sequence: AtomicUsize::new(i), value: UnsafeCell::new(MaybeUninit::uninit()) });
        }
        BoundedQueue {
            buffer: buffer.into_boxed_slice(),
            mask: capacity - 1,
            capacity,
            enqueue_pos: AtomicUsize::new(0),
            dequeue_pos: AtomicUsize::new(0),
            pushed: AtomicU64::new(0),
            popped: AtomicU64::new(0),
            dropped: AtomicU64::new(0),
            high_water: AtomicUsize::new(0),
        }
    }

    pub fn capacity(&self) -> usize {
        self.capacity
    }

    /// Approximate number of queued items (consistent on one side).
    pub fn len(&self) -> usize {
        self.enqueue_pos.load(Ordering::Relaxed) - self.dequeue_pos.load(Ordering::Relaxed)
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub fn pushed(&self) -> u64 {
        self.pushed.load(Ordering::Relaxed)
    }

    pub fn popped(&self) -> u64 {
        self.popped.load(Ordering::Relaxed)
    }

    pub fn dropped(&self) -> u64 {
        self.dropped.load(Ordering::Relaxed)
    }

    /// Largest observed backlog, in items.
    pub fn high_water_mark(&self) -> usize {
        self.high_water.load(Ordering::Relaxed)
    }

    /// Non-blocking push. `Err(value)` when the queue is full (counted as a drop).
    pub fn push(&self, value: T) -> Result<(), T> {
        let mut pos = self.enqueue_pos.load(Ordering::Relaxed);
        loop {
            let slot = &self.buffer[pos & self.mask];
            let sequence = slot.sequence.load(Ordering::Acquire);
            let diff = sequence as isize - pos as isize;
            if diff == 0 {
                if self
                    .enqueue_pos
                    .compare_exchange_weak(pos, pos.wrapping_add(1), Ordering::Relaxed, Ordering::Relaxed)
                    .is_ok()
                {
                    unsafe {
                        (*slot.value.get()).write(value);
                    }
                    slot.sequence.store(pos.wrapping_add(1), Ordering::Release);
                    self.pushed.fetch_add(1, Ordering::Relaxed);
                    self.note_backlog();
                    return Ok(());
                }
            } else if diff < 0 {
                self.dropped.fetch_add(1, Ordering::Relaxed);
                return Err(value);
            } else {
                pos = self.enqueue_pos.load(Ordering::Relaxed);
            }
        }
    }

    fn note_backlog(&self) {
        let mut current = self.high_water.load(Ordering::Relaxed);
        let len = self.len();
        while len > current {
            match self.high_water.compare_exchange_weak(current, len, Ordering::Relaxed, Ordering::Relaxed) {
                Ok(_) => break,
                Err(observed) => current = observed,
            }
        }
    }

    /// Non-blocking pop; `None` when empty.
    pub fn pop(&self) -> Option<T> {
        let mut pos = self.dequeue_pos.load(Ordering::Relaxed);
        loop {
            let slot = &self.buffer[pos & self.mask];
            let sequence = slot.sequence.load(Ordering::Acquire);
            let diff = sequence as isize - pos.wrapping_add(1) as isize;
            if diff == 0 {
                if self
                    .dequeue_pos
                    .compare_exchange_weak(pos, pos.wrapping_add(1), Ordering::Relaxed, Ordering::Relaxed)
                    .is_ok()
                {
                    let value = unsafe { (*slot.value.get()).assume_init_read() };
                    slot.sequence.store(pos.wrapping_add(self.mask + 1), Ordering::Release);
                    self.popped.fetch_add(1, Ordering::Relaxed);
                    return Some(value);
                }
            } else if diff < 0 {
                return None;
            } else {
                pos = self.dequeue_pos.load(Ordering::Relaxed);
            }
        }
    }

    /// Drain everything currently queued, dropping the items.
    pub fn clear(&self) -> u64 {
        let mut n = 0;
        while self.pop().is_some() {
            n += 1;
        }
        n
    }
}

impl<T> Drop for BoundedQueue<T> {
    fn drop(&mut self) {
        while self.pop().is_some() {}
    }
}

impl<T> std::fmt::Debug for BoundedQueue<T> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("BoundedQueue")
            .field("capacity", &self.capacity)
            .field("len", &self.len())
            .field("dropped", &self.dropped())
            .field("high_water", &self.high_water_mark())
            .finish()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;
    use std::thread;

    #[test]
    fn fifo_order_capacity_and_drops() {
        let q: BoundedQueue<u32> = BoundedQueue::with_capacity(3); // rounds to 4
        assert_eq!(q.capacity(), 4);
        for i in 0..4 {
            assert_eq!(q.push(i), Ok(()));
        }
        assert_eq!(q.len(), 4);
        assert_eq!(q.high_water_mark(), 4);
        assert_eq!(q.push(99), Err(99), "full queue rejects and returns the value");
        assert_eq!(q.dropped(), 1);
        assert_eq!(q.pop(), Some(0));
        assert_eq!(q.push(4), Ok(()));
        assert_eq!((0..4).map(|_| q.pop()).collect::<Vec<_>>(), vec![Some(1), Some(2), Some(3), Some(4)]);
        assert_eq!(q.pop(), None);
        assert_eq!(q.pushed(), 5);
        assert_eq!(q.popped(), 5);
    }

    #[test]
    fn wraps_many_times_without_growth() {
        let q: BoundedQueue<u64> = BoundedQueue::with_capacity(8);
        for i in 0..100_000u64 {
            assert_eq!(q.push(i), Ok(()));
            assert_eq!(q.pop(), Some(i));
            assert!(q.len() <= 8);
        }
        assert_eq!(q.dropped(), 0);
        assert_eq!(q.high_water_mark(), 1);
    }

    #[test]
    fn two_threads_stress_accounting_balances() {
        let q: Arc<BoundedQueue<u64>> = Arc::new(BoundedQueue::with_capacity(64));
        let total = 200_000u64;
        let retries = Arc::new(std::sync::atomic::AtomicU64::new(0));
        let producer = {
            let q = q.clone();
            let retries = retries.clone();
            thread::spawn(move || {
                for i in 0..total {
                    let mut v = i;
                    while let Err(back) = q.push(v) {
                        v = back;
                        retries.fetch_add(1, Ordering::Relaxed);
                        std::hint::spin_loop();
                    }
                }
            })
        };
        let mut expected = 0u64;
        while expected < total {
            if let Some(v) = q.pop() {
                assert_eq!(v, expected, "order preserved");
                expected += 1;
            }
        }
        producer.join().unwrap();
        // Every rejected push is counted as a drop, and nothing else is.
        assert_eq!(q.dropped(), retries.load(Ordering::Relaxed));
        assert_eq!(q.pushed(), total);
        assert_eq!(q.popped(), total);
        assert!(q.high_water_mark() <= 64);
        assert!(q.len() <= 64);
    }

    #[test]
    fn clear_drops_pending_items() {
        let q: BoundedQueue<Vec<u8>> = BoundedQueue::with_capacity(4);
        q.push(vec![1; 960]).unwrap();
        q.push(vec![2; 960]).unwrap();
        assert_eq!(q.clear(), 2);
        assert!(q.is_empty());
        assert_eq!(q.pop(), None);
    }
}
