"""UI v1.2: the loopback entry's read/control surface and desktop follow.

These tests drive the same authenticated loopback socket the MCP child uses,
with a real ``TaskController`` over a scripted backend and a journal in a
temporary store. No desktop, no model and no OpenCode child is touched: the
controller's dispatch is exercised through fakes, so a pass here means the
control surface behaves; it does not mean a real window was clicked.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from aivela.desktop_state.entities import to_ref
from aivela.desktop_state.store import DesktopState
from aivela.integration.follow import EntityFollow
from aivela.integration.mcp import PermissionDenied
from aivela.integration.task_control import (
    TaskControlClient,
    TaskControlServer,
    TaskControlError,
)
from aivela.integration.selflock import ActiveWriteBindings, TaskRuntime
from aivela.tasks.actions import ActionRefused, NoActiveTask, StaleRevision
from aivela.tasks.controller import PAUSED, RUNNING, UPDATING, TaskController
from freefall.tasks import TaskStore
from aivela.tasks.journal import TaskJournal

ORIGIN = "s_app"
WINDOW = "inst:0x1:7"


class Backend:
    """The minimal backend surface the controller calls."""

    def __init__(self):
        self.steers: list[tuple[str, str]] = []
        self.resumes: list[str] = []
        self.interrupts: list[str] = []
        self.submitted = 0

    async def submit(self, text, *, task_id=None):
        self.submitted += 1
        return {"task_id": task_id or "t1", "session_id": "oc1"}

    async def steer(self, task_id, reason):
        self.steers.append((task_id, reason))
        return {"applied": True, "status": "applied"}

    async def resume(self, task_id):
        self.resumes.append(task_id)
        return {"resumed": True}

    async def interrupt(self, task_id):
        self.interrupts.append(task_id)

    async def status(self, task_id):
        return {"status": "running"}


class Session:
    async def call(self, op, **args):
        return {"op": op}


def _stack(tmp_path, *, desktop=None):
    store = TaskStore(tmp_path / "tasks.sqlite")
    journal = TaskJournal(store.db, path=tmp_path / "tasks.sqlite")
    journal.migrate()
    runtime = TaskRuntime(act=_no_act, journal=journal)
    backend = Backend()
    controller = TaskController(backend, runtime, journal, bindings=ActiveWriteBindings(), origin=ORIGIN)
    server = TaskControlServer(
        runtime,
        session=Session(),
        bindings=controller.bindings,
        expected_session=ORIGIN,
        controller=controller,
        desktop_state=desktop,
    )
    return server, controller, runtime, backend


async def _no_act(lines):
    return [f"{line} (ok)" for line in lines]


async def _started(tmp_path, *, desktop=None):
    server, controller, runtime, backend = _stack(tmp_path, desktop=desktop)
    await server.start()
    await controller.start("fill the list", task_id="t1")
    return server, controller, runtime, backend


def _client(server, *, origin=ORIGIN, token=None):
    return TaskControlClient("127.0.0.1", server.port, token or server.token, origin)


# ------------------------------------------------------------------ protocol


def test_new_ops_still_need_the_token_and_the_bound_origin(tmp_path):
    async def go():
        server, *_ = _stack(tmp_path)
        await server.start()
        try:
            with pytest.raises(PermissionDenied):
                await _client(server, token="wrong").status()
            with pytest.raises(PermissionDenied):
                await _client(server, origin="s_other").status()
        finally:
            await server.stop()

    asyncio.run(go())


def test_unknown_op_is_refused(tmp_path):
    async def go():
        server, *_ = _stack(tmp_path)
        await server.start()
        try:
            with pytest.raises(PermissionDenied):
                await _client(server)._call("exec_shell", lines=["rm -rf /"])
        finally:
            await server.stop()

    asyncio.run(go())


def test_capabilities_reflect_the_attached_objects(tmp_path):
    async def go():
        server, *_ = _stack(tmp_path)
        await server.start()
        try:
            caps = await _client(server).capabilities()
            assert caps["pause"] and caps["resume"] and caps["revise"] and caps["cancel"]
            assert caps["stop_speaking"] is True
            # No desktop state was attached: no follow, no target tracking.
            assert caps["target_tracking"] is False
            assert caps["follow"] is False
        finally:
            await server.stop()

    asyncio.run(go())


def test_a_bare_entry_without_a_controller_says_so(tmp_path):
    async def go():
        server, controller, *_ = _stack(tmp_path)
        server.controller = None
        await server.start()
        try:
            caps = await _client(server).capabilities()
            assert caps["pause"] is False and caps["revise"] is False
            with pytest.raises(ActionRefused):
                await _client(server).pause("t1")
        finally:
            await server.stop()

    asyncio.run(go())


# -------------------------------------------------------------------- status


def test_status_carries_the_real_task_phase_and_verified_counts(tmp_path):
    async def go():
        server, controller, runtime, _ = await _started(tmp_path)
        try:
            await controller.confirm_plan("t1", True)
            view = await _client(server).status(task_id="t1")
            assert view["task"]["id"] == "t1"
            assert view["task"]["phase"] == RUNNING
            assert view["task"]["revision"] == 0
            assert view["task"]["verified_count"] == 0
            assert view["task"]["total"] is None
            assert view["desktop"]["authorized"] is False
            assert "target" not in view
        finally:
            await server.stop()

    asyncio.run(go())


# ------------------------------------------------------------------- control


def test_pause_is_accepted_and_the_phase_is_the_controllers(tmp_path):
    async def go():
        server, controller, *_ = await _started(tmp_path)
        try:
            await controller.confirm_plan("t1", True)
            answer = await _client(server).pause("t1")
            assert answer["accepted"] is True
            assert answer["request_id"]
            assert answer["task_id"] == "t1"
            assert answer["phase"] == PAUSED
            assert controller.states["t1"].status == PAUSED
        finally:
            await server.stop()

    asyncio.run(go())


def test_update_requires_the_current_revision_and_bumps_it(tmp_path):
    async def go():
        server, controller, runtime, backend = await _started(tmp_path)
        try:
            await controller.confirm_plan("t1", True)
            with pytest.raises(StaleRevision):
                await _client(server).update("t1", revision=9, instruction="sort by date")
            answer = await _client(server).update("t1", revision=0, instruction="sort by date")
            assert answer["accepted"] is True
            assert answer["revision"] == 1
            assert controller.states["t1"].revision == 1
            assert controller.states["t1"].status == UPDATING
            # The plan is not confirmed by the server: still frozen.
            assert runtime.get("t1").revision == 1
            assert backend.steers and backend.steers[-1][1] == "sort by date"
        finally:
            await server.stop()

    asyncio.run(go())


def test_update_needs_a_revision_at_all(tmp_path):
    async def go():
        server, controller, *_ = await _started(tmp_path)
        try:
            await controller.confirm_plan("t1", True)
            with pytest.raises(PermissionDenied):
                # Straight to the wire: the client's own signature insists on
                # a revision, the entry must refuse a request without one.
                await _client(server)._call("update", task_id="t1", instruction="x")
        finally:
            await server.stop()

    asyncio.run(go())


def test_resume_is_refused_without_a_verified_desktop(tmp_path):
    async def go():
        server, controller, runtime, backend = await _started(tmp_path)
        try:
            await controller.confirm_plan("t1", True)
            await controller.pause("t1")
            assert controller.states["t1"].status == PAUSED
            with pytest.raises(ActionRefused):
                await _client(server).resume("t1")
            assert controller.states["t1"].status == PAUSED
            assert backend.resumes == []
        finally:
            await server.stop()

    asyncio.run(go())


def test_resume_rechecks_the_window_and_the_last_action(tmp_path):
    async def go():
        state = _desktop_state()
        server, controller, runtime, backend = await _started(tmp_path, desktop=state)
        try:
            await controller.confirm_plan("t1", True)
            await _client(server).pause("t1")
            # A last action whose result is not known blocks the resume: the
            # journal says `executing`, so nothing may run again.
            journal = controller.journal
            journal.record_prepared("a0", "t1", 0, "act:click", None, {"count": 1})
            journal.mark_executing("a0")
            with pytest.raises(ActionRefused):
                await _client(server).resume("t1")
            assert backend.resumes == []
            journal.mark_unknown("a0", "interrupted")
            with pytest.raises(ActionRefused):
                await _client(server).resume("t1")
            assert backend.resumes == []
            # The same window, but the target was switched: still refused.
            journal.mark_verified("a0", {"done": True})
            state.scope.window = _Identity("inst:0x2:7")
            with pytest.raises(ActionRefused):
                await _client(server).resume("t1")
            assert backend.resumes == []
            # Back on the window the pause was taken on, last action verified:
            # now the controller resumes.
            state.scope.window = _Identity(WINDOW)
            answer = await _client(server).resume("t1")
            assert answer["accepted"] is True
            assert answer["phase"] == RUNNING
            assert backend.resumes == ["t1"]
        finally:
            await server.stop()

    asyncio.run(go())


def test_cancel_is_terminal_and_stop_speaking_is_not(tmp_path):
    async def go():
        server, controller, runtime, backend = await _started(tmp_path)
        try:
            await controller.confirm_plan("t1", True)
            answer = await _client(server).stop_speaking("t1")
            assert answer["accepted"] is True
            assert controller.states["t1"].status == RUNNING
            answer = await _client(server).cancel("t1")
            assert answer["phase"] == "cancelled"
            # A stopped task is not controlled again: the entry refuses.
            with pytest.raises(ActionRefused):
                await _client(server).pause("t1")
            with pytest.raises(NoActiveTask):
                await _client(server).cancel("nope")
            assert "t1" in backend.interrupts
        finally:
            await server.stop()

    asyncio.run(go())


def test_watch_reports_changes_and_is_bounded(tmp_path):
    async def go():
        server, controller, *_ = await _started(tmp_path)
        try:
            await controller.confirm_plan("t1", True)
            first = await _client(server).watch(since=0)
            base = first["seq"]
            await _client(server).pause("t1")
            later = await _client(server).watch(since=base)
            assert later["seq"] > base
            assert later["events"] and later["events"][-1]["phase"] == PAUSED
            assert all(event["seq"] > base for event in later["events"])
        finally:
            await server.stop()

    asyncio.run(go())


# -------------------------------------------------------------------- follow


def _ref(entity_id: str, *, table: str = "tbl-1", rect=(10, 20, 30, 12), name="Save"):
    return to_ref(
        {
            "role": "button",
            "name": name,
            "id": entity_id.split("#", 1)[-1],
            "path": entity_id.split("|", 1)[0],
            "x": rect[0],
            "y": rect[1],
            "w": rect[2],
            "h": rect[3],
        },
        table,
    )


class _Identity:
    def __init__(self, key):
        self._key = key

    def key(self):
        return self._key


class _Scope:
    def __init__(self):
        self.app = _Identity("app")
        self.window = _Identity(WINDOW)
        self.task_id = "t1"
        self.task_revision = 0

    def key(self):
        return (self.app.key(), self.window.key(), self.task_id)


def _desktop_state(*, refs=None, table="tbl-1"):
    state = DesktopState()
    state.scope = _Scope()
    state.refs = list(refs or [])
    state.table_id = table
    return state


def _entity_id(suffix="save"):
    return f"form|button#{suffix}"


def test_follow_upserts_a_found_entity_with_its_table_rect():
    state = _desktop_state(refs=[_ref(_entity_id())])
    follow = EntityFollow(state, clock=_Clock())
    annotation = follow.subscribe(_entity_id(), "t1", label="Save")
    entry = follow.resolve_one(annotation, force=True)
    assert entry["status"] == "upsert"
    assert entry["rect"] == [10, 20, 30, 12]
    # The rect is the table's, never claimed as screen coordinates.
    assert entry["space"] == "table"
    assert entry["window"] == WINDOW


def test_follow_removes_when_the_entity_is_gone_or_ambiguous():
    empty = _desktop_state(refs=[])
    follow = EntityFollow(empty, clock=_Clock())
    annotation = follow.subscribe(_entity_id(), "t1")
    entry = follow.resolve_one(annotation, force=True)
    assert entry["status"] == "remove" and entry["reason"] == "gone"

    twice = _desktop_state(refs=[_ref(_entity_id()), _ref(_entity_id())])
    follow = EntityFollow(twice, clock=_Clock())
    annotation = follow.subscribe(_entity_id(), "t1")
    entry = follow.resolve_one(annotation, force=True)
    assert entry["status"] == "remove" and entry["reason"] == "ambiguous"


def test_follow_removes_on_a_stale_table_or_a_revoked_target():
    stale = _desktop_state(refs=[_ref(_entity_id(), table="tbl-0")], table="tbl-1")
    follow = EntityFollow(stale, clock=_Clock())
    annotation = follow.subscribe(_entity_id(), "t1")
    assert follow.resolve_one(annotation, force=True)["status"] == "remove"

    revoked = _desktop_state(refs=[_ref(_entity_id())])
    revoked.scope = None
    follow = EntityFollow(revoked, clock=_Clock())
    annotation = follow.subscribe(_entity_id(), "t1")
    entry = follow.resolve_one(annotation, force=True)
    assert entry["status"] == "remove" and entry["reason"] == "no target authorized"


def test_follow_throttles_and_resolves_a_task():
    state = _desktop_state(refs=[_ref(_entity_id())])
    clock = _Clock()
    follow = EntityFollow(state, clock=clock)
    a = follow.subscribe(_entity_id(), "t1")
    follow.subscribe(_entity_id(), "t2")
    assert [e["annotation_id"] for e in follow.resolve_task("t1")] == [a]
    state.refs = []
    # Inside 250 ms the previous answer stands: no second walk of the table.
    assert follow.resolve_one(a)["status"] == "upsert"
    clock.now += 0.3
    assert follow.resolve_one(a)["status"] == "remove"


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now
