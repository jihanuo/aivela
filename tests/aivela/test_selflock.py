"""P1: background tasks do not lock themselves out, and writes are serialized."""

import asyncio
from types import SimpleNamespace

import pytest

from aivela.integration.selflock import ActionRefused, StaleRevision, TaskRuntime, session_act
from aivela.tasks.journal import TaskJournal
from freefall.tasks import TaskStore


def runtime(tmp_path, act, **kw):
    store = TaskStore(tmp_path / "tasks.sqlite")
    journal = TaskJournal(store.db, path=tmp_path / "tasks.sqlite")
    journal.migrate()
    rt = TaskRuntime(act=act, journal=journal, **kw)
    return rt, journal, store


class Act:
    """Stands in for the Session's act path and records how it was used."""

    def __init__(self, delay=0.02):
        self.delay = delay
        self.running = 0
        self.max_running = 0
        self.calls = []

    async def __call__(self, lines):
        self.running += 1
        self.max_running = max(self.max_running, self.running)
        self.calls.append(list(lines))
        try:
            await asyncio.sleep(self.delay)
            return {"ok": True}
        finally:
            self.running -= 1


def test_a_background_task_never_occupies_the_session_job(tmp_path):
    """The self-lock: Session.turn_busy looks at Session.job. A task parked
    there would make its own MCP call answer busy. It is not parked there."""

    class Session:
        def __init__(self):
            self.job = None
            self.busy_answers = 0

        def turn_busy(self):
            if self.job is not None:
                self.busy_answers += 1
                return True
            return False

        async def call(self, op, **kw):
            assert not self.turn_busy(), "the task's own call must not be told busy"
            return [f"{line} (ok)" for line in kw["lines"]]

    async def run():
        session = Session()
        rt, journal, store = runtime(tmp_path, session_act(session))
        rt.register("t1", "ses_1", revision=1)
        out = await rt.run_action("t1", 1, "act:click", ['click @"Search"'], action_id="a1")
        assert out["ok"] and out["result"] == ['click @"Search" (ok)']
        assert session.job is None and session.busy_answers == 0
        # The journal has the three steps of the one action.
        assert journal.action("a1")["status"] == "succeeded"
        assert journal.actions("t1")[0]["operation"] == "act:click"
        store.close()

    asyncio.run(run())


def test_two_tasks_never_write_the_desktop_at_the_same_time(tmp_path):
    async def run():
        act = Act()
        rt, journal, store = runtime(tmp_path, act)
        rt.register("t1", "ses_1", revision=1)
        rt.register("t2", "ses_2", revision=1)
        results = await asyncio.gather(
            rt.run_action("t1", 1, "act:click", ['click @"A"'], action_id="a1"),
            rt.run_action("t2", 1, "act:type", ['type "b"'], action_id="a2"),
            rt.run_action("t1", 1, "act:click", ['click @"C"'], action_id="a3"),
        )
        assert all(r["ok"] for r in results)
        assert act.max_running == 1
        assert act.calls == [['click @"A"'], ['type "b"'], ['click @"C"']]
        assert [a["action_id"] for a in journal.actions()] == ["a1", "a2", "a3"]
        assert rt.busy() is False
        store.close()

    asyncio.run(run())


def test_a_stale_revision_or_lost_authorization_is_refused_before_the_desktop(tmp_path):
    async def run():
        act = Act(0)
        authorized = {"t1": False}
        rt, journal, store = runtime(tmp_path, act, authorize=lambda t, r: authorized[t])
        rt.register("t1", "ses_1", revision=2)
        with pytest.raises(StaleRevision):
            await rt.run_action("t1", 1, "act:click", ['click @"A"'], action_id="old")
        with pytest.raises(ActionRefused):
            await rt.run_action("t1", 2, "act:click", ['click @"A"'], action_id="noauth")
        assert act.calls == [] and journal.actions() == []
        authorized["t1"] = True
        assert (await rt.run_action("t1", 2, "act:click", ['click @"A"'], action_id="a1"))["ok"]
        # The task moved on while an action waited for the writer: refused,
        # and nothing reached the desktop.
        rt.update("t1", 3)
        with pytest.raises(StaleRevision):
            await rt.run_action("t1", 2, "act:click", ['click @"B"'], action_id="a2")
        assert len(act.calls) == 1
        with pytest.raises(KeyError):
            rt.get("missing")
        with pytest.raises(ValueError):
            rt.register("t1", "ses_again")
        store.close()

    asyncio.run(run())


def test_a_version_check_that_fails_while_waiting_refuses_the_action(tmp_path):
    async def run():
        act = Act(0)
        seen = []

        def check(task_id, revision):
            seen.append((task_id, revision))
            return len(seen) < 2  # passes the first check, fails the second

        rt, journal, store = runtime(tmp_path, act, check_version=check)
        rt.register("t1", "ses_1", revision=1)
        with pytest.raises(StaleRevision):
            await rt.run_action("t1", 1, "act:click", ['click @"A"'], action_id="a1")
        assert act.calls == [] and journal.actions() == []
        store.close()

    asyncio.run(run())


def test_a_timeout_is_unknown_not_failed(tmp_path):
    class Hangs:
        async def __call__(self, lines):
            await asyncio.sleep(10)

    async def run():
        rt, journal, store = runtime(tmp_path, Hangs())
        rt.register("t1", "ses_1", revision=1)
        with pytest.raises(TimeoutError):
            await rt.run_action("t1", 1, "act:type", ['type "x"'], action_id="a1", timeout_s=0.05)
        a = journal.action("a1")
        assert a["status"] == "unknown" and a["evidence"] == {"error": "interrupted"}
        assert journal.actions(status="failed") == []
        store.close()

    asyncio.run(run())


def test_a_paused_task_dispatches_nothing(tmp_path):
    async def run():
        act = Act(0)
        rt, journal, store = runtime(tmp_path, act)
        rt.register("t1", "ses_1", revision=1)
        rt.update("t1", 1, status="paused")
        with pytest.raises(ActionRefused, match="paused"):
            await rt.run_action("t1", 1, "act:click", ['click @"A"'], action_id="a1")
        assert act.calls == []
        store.close()

    asyncio.run(run())
