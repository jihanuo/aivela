"""P4.1 producer B - decode pool contracts (L1, pure asyncio + threads, no decoder).

Pool-level ``wait(job)`` resolves with the Job; ``job.error`` carries failures
(the adapter maps them to typed exceptions).
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from aivela.p4_asr import DecodePool, JobDiscarded, PoolOverflow, PoolRejected
from p4_async_helpers import run, until


def live_true():
    return True


def test_preview_coalesces_into_queued_preview_and_both_waiters_get_newest():
    gate = threading.Event()
    ran = []

    async def go():
        pool = DecodePool(workers=1, max_pending=8)
        pool.start()
        # A long running job occupies the only worker, so later previews stay queued.
        j0 = pool.submit_final("busy", lambda: (ran.append("run0"), gate.wait(5), "0")[2], live=live_true)
        await until(lambda: pool.inflight == 1)
        j1 = pool.submit_preview("s", lambda: (ran.append("p1"), "p1")[1], live=live_true)
        j2 = pool.submit_preview("s", lambda: (ran.append("p2"), "p2")[1], live=live_true)
        assert pool.pending == 1                       # one queued job: the newer preview replaced the older
        assert pool.stats["merged_previews"] == 1
        gate.set()
        r1 = await pool.wait(j1)                       # a waiter that arrives after the merge is forwarded
        r2 = await pool.wait(j2)
        await pool.wait(j0)
        snap = await pool.aclose()
        assert r1 is r2 and r1.kind == "preview"
        assert ran == ["run0", "p2"]                   # p1 never ran; its waiter received the newer result
        assert snap["pending"] == 0 and snap["inflight"] == 0 and snap["worker_alive"] == 0
    run(go())


def test_final_runs_before_older_queued_previews_of_other_streams():
    order = []
    gate = threading.Event()

    async def go():
        pool = DecodePool(workers=1, max_pending=8)
        pool.start()
        pool.submit_final("busy", lambda: (gate.wait(5), "busy")[1], live=live_true)
        await until(lambda: pool.inflight == 1)
        for i in range(4):
            pool.submit_preview(f"s{i}", lambda i=i: (order.append(f"preview{i}"), i)[1], live=live_true)
        assert pool.pending == 4                       # queued previews are counted by the bound
        final = pool.submit_final("s9", lambda: (order.append("final"), "f")[1], live=live_true)
        assert pool.pending == 4                       # finals never take preview capacity
        gate.set()
        job = await pool.wait(final)
        await until(lambda: pool.pending == 0 and pool.inflight == 0)
        await pool.aclose()
        assert order[0] == "final"                     # the final left the queue before four older previews
        assert job.kind == "final" and job.result == "f" and job.error is None
    run(go())


def test_final_absorbs_queued_preview_and_is_never_displaced():
    ran = []
    gate = threading.Event()

    async def go():
        pool = DecodePool(workers=1, max_pending=8)
        pool.start()
        pool.submit_final("busy", lambda: (gate.wait(5), "busy")[1], live=live_true)
        await until(lambda: pool.inflight == 1)
        prev = pool.submit_preview("s", lambda: (ran.append("preview"), "p")[1], live=live_true)
        fin = pool.submit_final("s", lambda: (ran.append("final"), "f")[1], live=live_true)
        assert pool.stats["absorbed_previews"] == 1 and pool.pending == 0
        with pytest.raises(PoolRejected) as info:      # a new preview cannot displace the queued final
            pool.submit_preview("s", lambda: "late", live=live_true)
        assert info.value.code == "finalizing"
        with pytest.raises(PoolRejected):              # one final per stream
            pool.submit_final("s", lambda: "again", live=live_true)
        gate.set()
        r = await pool.wait(prev)                      # the preview's waiter gets the final's result
        await pool.wait(fin)
        await pool.aclose()
        assert r.kind == "final" and r.result == "f" and ran == ["final"]
    run(go())


def test_queue_is_bounded_and_overflow_queues_nothing():
    gate = threading.Event()

    async def go():
        pool = DecodePool(workers=1, max_pending=2)
        pool.start()
        pool.submit_final("busy", lambda: (gate.wait(5), 0)[1], live=live_true)
        await until(lambda: pool.inflight == 1)
        pool.submit_preview("a", lambda: 1, live=live_true)
        pool.submit_preview("b", lambda: 2, live=live_true)
        with pytest.raises(PoolOverflow):
            pool.submit_preview("c", lambda: 3, live=live_true)
        assert pool.pending == 2 and pool.stats["overflow"] == 1
        pool.submit_preview("a", lambda: "newer", live=live_true)   # a merge needs no capacity
        assert pool.pending == 2
        fin = pool.submit_final("c", lambda: 3, live=live_true)     # finals are never refused for capacity
        assert fin.kind == "final"
        gate.set()
        await until(lambda: pool.pending == 0 and pool.inflight == 0)
        await pool.aclose()
    run(go())


def test_cancel_drops_queued_job_and_discards_late_result():
    calls = []
    gate = threading.Event()

    async def go():
        pool = DecodePool(workers=1, max_pending=8)
        pool.start()
        running = pool.submit_preview("s", lambda: (gate.wait(5), "late")[1], live=live_true,
                                      on_done=lambda job: calls.append(("done", job.kind)))
        await until(lambda: pool.inflight == 1)
        queued = pool.submit_preview("s", lambda: (calls.append("queued-ran"), "q")[1], live=live_true)
        assert pool.cancel("s") == 1                   # the queued job is dropped; the running one is marked
        assert running.cancelled.is_set() and queued.cancelled.is_set()
        gate.set()
        r_q, r_r = await pool.wait(queued), await pool.wait(running)
        snap = await pool.aclose()
        assert isinstance(r_q.error, JobDiscarded) and isinstance(r_r.error, JobDiscarded)
        assert calls == []                             # the hook never ran; the queued job never executed
        assert snap["discarded"] == 2 and snap["pending"] == 0 and snap["inflight"] == 0
    run(go())


def test_withdrawn_stream_result_is_discarded_by_live_predicate():
    seen = []
    flag = {"live": True}
    gate = threading.Event()

    async def go():
        pool = DecodePool(workers=1, max_pending=8)
        pool.start()
        job = pool.submit_final("s", lambda: (gate.wait(5), "text")[1], live=lambda: flag["live"],
                                on_done=lambda j: seen.append(j.result))
        await until(lambda: pool.inflight == 1)
        flag["live"] = False                           # revoked while the worker was still running
        gate.set()
        r = await pool.wait(job)
        await pool.aclose()
        assert isinstance(r.error, JobDiscarded) and seen == [] and pool.stats["discarded"] == 1
    run(go())


def test_jobs_of_one_stream_run_in_order_and_never_concurrently():
    log: list[tuple[str, str]] = []
    active: dict[str, int] = {}
    lock = threading.Lock()
    problems: list[str] = []

    async def go():
        pool = DecodePool(workers=4, max_pending=16)
        pool.start()

        def make(key: str, kind: str):
            def run_job():
                with lock:
                    if active.get(key):
                        problems.append(f"{kind} of {key} overlapped another job of the same stream")
                    active[key] = 1
                time.sleep(0.003)
                with lock:
                    log.append((key, kind))
                    active[key] = 0
                return kind
            return run_job

        for _ in range(2):                             # two rounds; a stream's next job waits for its final
            round_jobs = []
            for i in range(3):
                key = f"s{i}"
                preview = pool.submit_preview(key, make(key, "preview"), live=live_true)
                round_jobs.append(preview)
                await until(lambda: preview.started_ns != 0)   # the preview runs before its final is queued
                round_jobs.append(pool.submit_final(key, make(key, "final"), live=live_true))
            await asyncio.gather(*(pool.wait(j) for j in round_jobs))
        await pool.aclose()
        per_key: dict[str, list[str]] = {}
        for key, kind in log:
            per_key.setdefault(key, []).append(kind)
        assert per_key == {f"s{i}": ["preview", "final"] * 2 for i in range(3)}   # FIFO per stream
        assert problems == []
    run(go())


def test_one_waiter_timing_out_does_not_affect_the_job_or_other_waiters():
    gate = threading.Event()

    async def go():
        pool = DecodePool(workers=1, max_pending=8)
        pool.start()
        job = pool.submit_final("s", lambda: (gate.wait(5), "ok")[1], live=live_true)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(pool.wait(job), 0.02)
        assert not job.cancelled.is_set()              # the caller's timeout is not the job's cancellation
        gate.set()
        other = await asyncio.wait_for(pool.wait(job), 2)   # a second waiter still gets the result
        assert other.result == "ok" and other.error is None
        await pool.aclose()
    run(go())


def test_pool_rejects_submissions_after_close():
    async def go():
        pool = DecodePool(workers=1)
        pool.start()
        await pool.aclose()
        with pytest.raises(PoolRejected) as info:
            pool.submit_preview("s", lambda: 1, live=live_true)
        assert info.value.code == "pool_closed"
        assert pool.snapshot()["worker_alive"] == 0
    run(go())
