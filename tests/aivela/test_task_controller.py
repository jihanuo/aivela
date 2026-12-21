"""P4: the user's intents become task state changes, with the two protocols
(modify, pause) and the rule that a late completion never revives a task."""

import asyncio

import pytest

from aivela.integration.selflock import TaskRuntime
from aivela.runtime.opencode.backend import OpenCodeBackend
from aivela.tasks.controller import TaskController
from aivela.tasks.journal import TaskJournal
from freefall.tasks import TaskStore

from opencode_fakes import FakeClient


class Act:
    def __init__(self):
        self.calls = []
        self.gate = None

    async def __call__(self, lines):
        self.calls.append(list(lines))
        if self.gate is not None:
            await self.gate.wait()
        return {"ok": True}


def make(tmp_path, *, steer_delivery="steer", local_stop=None):
    store = TaskStore(tmp_path / "tasks.sqlite")
    journal = TaskJournal(store.db, path=tmp_path / "tasks.sqlite")
    journal.migrate()
    client = FakeClient(steer_delivery=steer_delivery)
    backend = OpenCodeBackend(client)
    act = Act()
    runtime = TaskRuntime(act=act, journal=journal)
    c = TaskController(backend, runtime, journal, local_stop=local_stop, pause_grace_s=0.2)
    return c, client, runtime, journal, act, store


def test_status_answers_from_verified_facts_and_creates_nothing(tmp_path):
    async def run():
        c, client, runtime, journal, act, store = make(tmp_path)
        s = await c.start("write 10 records", constraints={"count": 10})
        assert s["status"] == "running" and s["revision"] == 0
        journal.record_prepared("a1", s["task_id"], 0, "act:type", "field", {"count": 1})
        journal.mark_executing("a1")
        journal.mark_succeeded("a1", {"result_count": 1})
        journal.mark_verified("a1", {"written": 1})
        status = await c.status(s["task_id"])
        # Only verified work counts: 3 written, 7 remaining, task keeps running.
        assert status["progress"]["verified"] == 1 and status["progress"]["remaining"] == 9
        assert status["control"]["status"] == "running"
        assert len(client.prompts) == 1
        with pytest.raises(KeyError):
            await c.status("nope")
        store.close()

    asyncio.run(run())


def test_pause_freezes_at_once_and_waits_for_the_action_in_flight(tmp_path):
    async def run():
        c, client, runtime, journal, act, store = make(tmp_path)
        s = await c.start("write 10 records")
        tid = s["task_id"]
        # Nothing in flight: paused at once.
        paused = await c.pause(tid)
        assert paused["status"] == "paused"
        # An action in flight: pausing until it lets go, never paused early.
        await c.resume(tid, target_ok=True, last_action_ok=True)
        act.gate = asyncio.Event()
        running = asyncio.create_task(runtime.run_action(tid, 0, "act:type", ['type "a"'], action_id="a1"))
        await asyncio.sleep(0.02)
        pause = asyncio.create_task(c.pause(tid))
        await asyncio.sleep(0.05)
        assert c.states[tid].status == "pausing"
        assert pause.done() is False
        act.gate.set()
        result = await pause
        assert result["status"] == "paused"
        await running
        # Frozen: no new action dispatches.
        with pytest.raises(Exception, match="paused"):
            await runtime.run_action(tid, 0, "act:type", ['type "b"'], action_id="a2")
        store.close()

    asyncio.run(run())


def test_update_bumps_the_revision_and_waits_for_the_plan_to_be_confirmed(tmp_path):
    async def run():
        c, client, runtime, journal, act, store = make(tmp_path)
        s = await c.start("write 10 records")
        tid = s["task_id"]
        updated = await c.update(tid, {"skip": ["type B"]}, "skip type B from now on")
        assert updated["revision"] == 1 and updated["status"] == "updating"
        assert updated["constraints"] == {"skip": ["type B"]}
        assert updated["steer"]["applied"] is True
        # The revision and constraints are on record.
        revs = journal.revisions(tid)
        assert revs[0]["revision"] == 1 and revs[0]["constraints"] == {"skip": ["type B"]}
        # Frozen until the plan is confirmed against the constraints.
        with pytest.raises(Exception, match="updating"):
            await runtime.run_action(tid, 1, "act:type", ['type "b"'], action_id="a2")
        confirmed = await c.confirm_plan(tid, True)
        assert confirmed["status"] == "running" and confirmed["plan_confirmed"] is True
        # A queued steer is reported as queued, and the task still waits.
        c2, client2, runtime2, journal2, act2, store2 = make(tmp_path / "second", steer_delivery="queue")
        s2 = await c2.start("write 10 records")
        upd = await c2.update(s2["task_id"], {"skip": ["type C"]}, "skip type C")
        assert upd["steer"]["applied"] is False and upd["steer"]["status"] == "queued"
        assert upd["status"] == "updating"
        refused = await c2.confirm_plan(s2["task_id"], False)
        assert refused["status"] == "paused" and refused["plan_confirmed"] is False
        store.close()
        store2.close()

    asyncio.run(run())


def test_update_voids_queued_old_revision_actions_and_runs_new_ones(tmp_path):
    async def run():
        c, client, runtime, journal, act, store = make(tmp_path)
        s = await c.start("write 10 records")
        tid = s["task_id"]
        act.gate = asyncio.Event()
        first = asyncio.create_task(runtime.run_action(tid, 0, "act:type", ['type "a"'], action_id="a1"))
        while not act.calls:
            await asyncio.sleep(0.01)
        second = asyncio.create_task(runtime.run_action(tid, 0, "act:type", ['type "b"'], action_id="a2"))
        await asyncio.sleep(0.02)
        updating = asyncio.create_task(c.update(tid, {"skip": ["type B"]}, "skip type B"))
        await asyncio.sleep(0.05)
        act.gate.set()
        await first
        # The queued old-revision action never reaches the desktop.
        with pytest.raises(Exception):
            await second
        updated = await updating
        assert updated["revision"] == 1 and updated["status"] == "updating"
        assert act.calls == [['type "a"']]
        # Old revision refused at the runtime; new revision only after confirm.
        with pytest.raises(Exception):
            await runtime.run_action(tid, 0, "act:type", ['type "c"'], action_id="a3")
        with pytest.raises(Exception, match="updating"):
            await runtime.run_action(tid, 1, "act:type", ['type "c"'], action_id="a3")
        await c.confirm_plan(tid, True)
        out = await runtime.run_action(tid, 1, "act:type", ['type "c"'], action_id="a3")
        assert out["ok"] is True and journal.actions(tid)[-1]["revision"] == 1
        store.close()

    asyncio.run(run())


def test_resume_verifies_the_target_and_the_last_action_first(tmp_path):
    async def run():
        c, client, runtime, journal, act, store = make(tmp_path)
        s = await c.start("write 10 records")
        tid = s["task_id"]
        await c.pause(tid)
        before = len(client.prompts)
        refused = await c.resume(tid, target_ok=False, last_action_ok=True)
        assert refused["resumed"] is False and refused["status"] == "paused"
        assert len(client.prompts) == before
        ok = await c.resume(tid, target_ok=True, last_action_ok=True)
        assert ok["resumed"] is True and ok["status"] == "running"
        store.close()

    asyncio.run(run())


def test_cancel_and_stop_cannot_be_undone_by_a_late_completion(tmp_path):
    async def run():
        c, client, runtime, journal, act, store = make(tmp_path)
        s = await c.start("write 10 records")
        tid = s["task_id"]
        from aivela.runtime.opencode.events import NormalizedEvent

        cancelled = await c.cancel(tid)
        assert cancelled["status"] == "cancelled" and len(client.interrupts) == 1
        late = await c.on_event(tid, NormalizedEvent("session.idle", "ses", "evt", 9, 1.0, {}))
        assert late == {"ignored": True, "status": "cancelled"}
        assert c.states[tid].status == "cancelled"
        # And a second cancel is a no-op for the state.
        assert (await c.cancel(tid))["status"] == "cancelled"

        # Stop: the local stop comes first, then the backend is interrupted.
        order = []
        s2 = await c.start("another task", task_id="t2")

        def local_stop(task_id):
            order.append("local")

        c.local_stop = local_stop
        original = client.interrupt

        async def interrupt(sid):
            order.append("backend")
            await original(sid)

        client.interrupt = interrupt
        stopped = await c.stop("t2")
        assert stopped["status"] == "stopped" and order == ["local", "backend"]
        assert (await c.on_event("t2", NormalizedEvent("session.idle", "ses", "evt", 9, 1.0, {})))["ignored"]
        store.close()

    asyncio.run(run())


def test_completion_ends_the_task_once_and_progress_says_to_verify_on_unknown(tmp_path):
    async def run():
        c, client, runtime, journal, act, store = make(tmp_path)
        s = await c.start("write 10 records")
        tid = s["task_id"]
        from aivela.runtime.opencode.events import NormalizedEvent

        done = await c.on_event(tid, NormalizedEvent("session.idle", "ses", "evt", 9, 1.0, {}))
        assert done == {"done": True} and c.states[tid].status == "done"
        again = await c.on_event(tid, NormalizedEvent("session.idle", "ses", "evt2", 10, 1.0, {}))
        assert again["ignored"] is True and c.states[tid].status == "done"
        with pytest.raises(Exception, match="done"):
            await runtime.run_action(tid, 0, "act:type", ['type "x"'], action_id="a9")
        # With no journal the answer says so instead of inventing numbers.
        bare = TaskController(c.backend, runtime, None)
        await bare.start("x", task_id="t9")
        status = await bare.status("t9")
        assert status["progress"] == {"verified": 0, "note": "no journal"}
        store.close()

    asyncio.run(run())
