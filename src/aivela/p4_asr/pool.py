"""P4.1 producer B - bounded decode pool.

The sherpa-onnx recognizer is synchronous, so every decode runs on a worker
thread and the event loop only awaits a future. What this pool guarantees:

* **Bounded** - at most ``max_pending`` jobs may be queued (one queued job per
  stream, coalesced). A preview beyond the bound raises ``PoolOverflow`` before
  anything is queued. Finals are bounded per stream by construction (one per
  stream) and are never refused for capacity.
* **Coalescing** - a queued preview for a stream is replaced by a newer preview for
  the same stream: both waiters receive the newer result and one decode runs
  instead of two. Callers must therefore pass runs whose result covers the older
  input (a monotonic cumulative decode).
* **Final priority** - a worker always takes queued finals before queued previews,
  whatever their age; a queued final is never displaced by a preview; a final
  absorbs the stream's queued preview so the end-point decode is not delayed
  behind a stale hypothesis.
* **Per-stream order** - one job per stream at a time, first in first out, so
  a decoder stream is only ever touched by one thread and in submission order.
* **Cancellation** - ``cancel(key)`` drops the stream's queued job and marks a
  running one; a late result is discarded: it is never delivered and the done
  hook never runs for it.
* **No backlog** - ``aclose()`` drops everything queued, marks what is running
  and joins the worker threads with a bounded wait.

Every waiter gets its own future (``wait(job)``), so one caller timing out never
cancels another caller's wait and the job itself always runs to completion or
discard. Event-loop state (slots, ready order, stats) is only touched on the
loop thread; workers take work through a condition variable and hand results
back with ``call_soon_threadsafe``.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from typing import Any, Callable

KIND_PREVIEW = "preview"
KIND_FINAL = "final"


class PoolOverflow(RuntimeError):
    """The preview queue is full; the job was not queued."""

    def __init__(self, pending: int, limit: int):
        super().__init__(f"decode queue full ({pending}/{limit})")
        self.code = "queue_full"


class PoolRejected(RuntimeError):
    """The stream cannot accept this job (finalizing, cancelled or pool closed)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code


class JobDiscarded(RuntimeError):
    """The job's result was thrown away: the stream was cancelled or closed first."""

    def __init__(self, reason: str = "cancelled"):
        super().__init__(f"decode result discarded ({reason})")
        self.code = "discarded"
        self.reason = reason


class Job:
    __slots__ = ("key", "kind", "run", "live", "on_done", "waiters", "cancelled", "data",
                 "result", "error", "text", "settled", "submitted_ns", "started_ns", "finished_ns",
                 "superseded_by")

    def __init__(self, key, kind, run, live, on_done, data):
        self.key = key
        self.kind = kind
        self.run = run
        self.live = live
        self.on_done = on_done
        self.waiters: list[asyncio.Future] = []
        self.cancelled = threading.Event()
        self.data = data
        self.result: Any = None
        self.error: BaseException | None = None
        self.text: str | None = None
        self.settled = False
        self.submitted_ns = time.monotonic_ns()
        self.started_ns = 0
        self.finished_ns = 0
        self.superseded_by: "Job | None" = None

    @property
    def elapsed_ms(self) -> float:
        """Wall time of the decode itself on the worker thread."""
        if not self.started_ns or not self.finished_ns:
            return 0.0
        return (self.finished_ns - self.started_ns) / 1e6

    @property
    def queued_ms(self) -> float:
        """Time spent queued before a worker took the job."""
        if not self.started_ns:
            return 0.0
        return max(0.0, (self.started_ns - self.submitted_ns) / 1e6)


class _Slot:
    __slots__ = ("running", "queued", "closed")

    def __init__(self):
        self.running: Job | None = None
        self.queued: Job | None = None    # the one job waiting for this stream
        self.closed = False


class DecodePool:
    def __init__(self, *, workers: int = 1, max_pending: int = 64, thread_name: str = "aivela-p4-asr-decode"):
        self.workers = max(1, int(workers))
        self.max_pending = max(1, int(max_pending))
        self.thread_name = thread_name
        self._slots: dict[Any, _Slot] = {}
        self._order_finals: deque = deque()      # keys with a queued final, submission order
        self._order_previews: deque = deque()    # keys with a queued preview, submission order
        self._pending = 0
        self._closing = False
        self._closed = False
        self._started = False
        self._cond = threading.Condition()
        self._threads: list[threading.Thread] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self.stats = {
            "previews": 0, "merged_previews": 0, "absorbed_previews": 0, "overflow": 0, "finals": 0,
            "started": 0, "finished": 0, "discarded": 0, "errors": 0, "dropped_queued": 0,
        }

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._closed:
            raise PoolRejected("pool_closed")
        if self._started:
            return
        self._loop = asyncio.get_running_loop()
        self._started = True
        for i in range(self.workers):
            t = threading.Thread(target=self._worker, name=f"{self.thread_name}-{i}", daemon=True)
            t.start()
            self._threads.append(t)

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def pending(self) -> int:
        """Queued (not yet started) jobs."""
        return self._pending

    @property
    def inflight(self) -> int:
        """Jobs a worker is executing right now."""
        return sum(1 for s in self._slots.values() if s.running is not None)

    @property
    def worker_alive(self) -> int:
        return sum(1 for t in self._threads if t.is_alive())

    def snapshot(self) -> dict[str, Any]:
        return {**self.stats, "pending": self._pending, "inflight": self.inflight,
                "slots": len(self._slots), "worker_alive": self.worker_alive, "closed": self._closed}

    # ------------------------------------------------------------- submit
    def _ensure_open(self) -> None:
        if self._closed or not self._started:
            raise PoolRejected("pool_closed" if self._closed else "pool_not_started")

    def _slot(self, key) -> _Slot:
        slot = self._slots.get(key)
        if slot is None:
            slot = self._slots[key] = _Slot()
        if slot.closed:
            raise PoolRejected("cancelled")
        return slot

    @staticmethod
    def _take_over(old: Job | None, job: Job) -> None:
        """``job`` supersedes a queued ``old``: its waiters move over, ``old`` never runs."""
        if old is not None:
            job.waiters.extend(old.waiters)
            old.waiters.clear()
            old.superseded_by = job

    def submit_preview(self, key, run: Callable[[], Any], *, live: Callable[[], bool],
                       on_done: Callable[[Job], None] | None = None, data: Any = None) -> Job:
        """Queue a best-effort preview. Replaces the stream's queued preview when there is one."""
        self._ensure_open()
        with self._cond:
            slot = self._slot(key)
            if slot.queued is not None and slot.queued.kind == KIND_FINAL:
                raise PoolRejected("finalizing")
            old = slot.queued
            if old is None and self._pending >= self.max_pending:
                # Only a *new* queued preview takes capacity; a merge replaces a job and is net zero.
                self.stats["overflow"] += 1
                raise PoolOverflow(self._pending, self.max_pending)
            job = Job(key, KIND_PREVIEW, run, live, on_done, data)
            if old is not None:
                self._take_over(old, job)
                self.stats["merged_previews"] += 1
            else:
                self._pending += 1
                self._order_previews.append(key)
            slot.queued = job
            self.stats["previews"] += 1
            self._cond.notify_all()
        return job

    def submit_final(self, key, run: Callable[[], Any], *, live: Callable[[], bool],
                     on_done: Callable[[Job], None] | None = None, data: Any = None) -> Job:
        """Queue the stream's single final. Absorbs a queued preview; never refused for capacity."""
        self._ensure_open()
        with self._cond:
            slot = self._slot(key)
            if slot.queued is not None and slot.queued.kind == KIND_FINAL:
                raise PoolRejected("finalizing")
            job = Job(key, KIND_FINAL, run, live, on_done, data)
            old = slot.queued
            if old is not None:                          # the queued preview joins the final
                self._take_over(old, job)
                self._pending -= 1
                self._order_previews.remove(key)
                self.stats["absorbed_previews"] += 1
            slot.queued = job
            self._order_finals.append(key)
            self.stats["finals"] += 1
            self._cond.notify_all()
        return job

    def wait(self, job: Job) -> asyncio.Future:
        """A private future for this caller. Waiting never affects the job or other waiters.

        A job that was superseded by a merge forwards to its successor, so a waiter that
        arrives *after* the merge still receives the newer job's result.
        """
        while job.superseded_by is not None:
            job = job.superseded_by
        fut = self._loop.create_future()
        if job.settled:
            fut.set_result(job)
        else:
            job.waiters.append(fut)
        return fut

    def cancel(self, key) -> int:
        """Withdraw a stream: the queued job is dropped, a running job's late result is discarded."""
        with self._cond:
            slot = self._slots.get(key)
            if slot is None:
                return 0
            dropped = 1 if slot.queued is not None else 0
            self._drop_pending(key, "cancelled")
            slot.closed = True
            if slot.running is None:
                del self._slots[key]
            else:
                slot.running.cancelled.set()
            self.stats["dropped_queued"] += dropped
            self._cond.notify_all()
        return dropped

    def _dequeue(self, key, job: Job) -> None:
        order = self._order_finals if job.kind == KIND_FINAL else self._order_previews
        try:
            order.remove(key)
        except ValueError:
            pass

    def _drop_pending(self, key, reason: str) -> None:
        """Drop a stream's queued job (loop thread, lock held by the caller)."""
        slot = self._slots.get(key)
        if slot is None or slot.queued is None:
            return
        job, slot.queued = slot.queued, None
        if job.kind == KIND_PREVIEW:
            self._pending -= 1
        self._dequeue(key, job)
        job.cancelled.set()
        job.error = JobDiscarded(reason)
        job.finished_ns = time.monotonic_ns()
        self.stats["discarded"] += 1
        self._resolve(job)

    def _resolve(self, job: Job) -> None:
        job.settled = True
        for fut in job.waiters:
            if not fut.done():
                fut.set_result(job)
        job.waiters.clear()

    # ------------------------------------------------------------- worker side
    def _take(self) -> Job | None:
        """Worker thread, lock held: the oldest runnable final, else the oldest runnable preview."""
        for order in (self._order_finals, self._order_previews):
            for key in list(order):
                slot = self._slots.get(key)
                if slot is None or slot.closed or slot.queued is None:
                    order.remove(key)
                    continue
                if slot.running is not None:
                    continue                          # per-stream order: wait for the running job
                job, slot.queued = slot.queued, None
                slot.running = job
                order.remove(key)
                if job.kind == KIND_PREVIEW:           # the bound counts queued previews only
                    self._pending -= 1
                self.stats["started"] += 1
                return job
        return None

    def _worker(self) -> None:  # worker thread
        while True:
            with self._cond:
                while True:
                    if self._closing:
                        return
                    job = self._take()
                    if job is not None:
                        break
                    self._cond.wait(timeout=0.5)
            job.started_ns = time.monotonic_ns()
            result: Any = None
            error: BaseException | None = None
            if job.cancelled.is_set():
                error = JobDiscarded("cancelled before start")
            else:
                try:
                    result = job.run()
                except Exception as exc:  # noqa: BLE001
                    error = exc
            job.finished_ns = time.monotonic_ns()
            loop = self._loop
            if loop is not None:
                try:
                    loop.call_soon_threadsafe(self._deliver, job, result, error)
                except RuntimeError:  # loop already closed at interpreter exit
                    pass

    def _deliver(self, job: Job, result: Any, error: BaseException | None) -> None:  # loop thread
        with self._cond:
            slot = self._slots.get(job.key)
            if slot is not None and slot.running is job:
                slot.running = None
                if slot.closed and slot.queued is None:
                    self._slots.pop(job.key, None)
            self.stats["finished"] += 1
            self._cond.notify_all()                   # the stream's queued job may be runnable now
        if job.cancelled.is_set() or not self._is_live(job):
            # Withdrawn before the result arrived: never delivered, the done hook never runs.
            self.stats["discarded"] += 1
            if not isinstance(job.error, JobDiscarded):
                job.error = JobDiscarded("stream withdrawn")
            self._resolve(job)
        else:
            job.result = result
            job.error = error
            if job.on_done is not None:
                try:
                    job.on_done(job)            # also on error: the hook decides how a failure is reported
                except Exception as exc:  # noqa: BLE001
                    job.error = exc
            if job.error is not None:
                self.stats["errors"] += 1
            self._resolve(job)

    @staticmethod
    def _is_live(job: Job) -> bool:
        try:
            return bool(job.live())
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------- close
    async def aclose(self, timeout: float = 2.0) -> dict[str, Any]:
        if self._closed:
            return self.snapshot()
        self._closed = True
        with self._cond:
            for key in list(self._slots):
                self._drop_pending(key, "pool closed")
                slot = self._slots[key]
                slot.closed = True
                if slot.running is None:
                    del self._slots[key]
                else:
                    slot.running.cancelled.set()
            self._closing = True
            self._cond.notify_all()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        for t in self._threads:
            remaining = deadline - loop.time()
            if remaining > 0 and t.is_alive():
                await loop.run_in_executor(None, t.join, remaining)
        return self.snapshot()
