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
from aivela.desktop_state.subscriber import DesktopStateSubscriber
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
from freefall.elements import ElementTable
from freefall.tasks import TaskStore
from aivela.tasks.journal import TaskJournal

ORIGIN = "s_app"
WINDOW = "inst:0x1:7"


class Backend:
    """The minimal backend surface the controller calls."""

    def __init__(self, steer_result=None, steer_error=None):
        self.steers: list[tuple[str, str]] = []
        self.resumes: list[str] = []
        self.interrupts: list[str] = []
        self.submitted = 0
        self.steer_result = dict(steer_result or {"applied": True, "status": "applied"})
        self.steer_error = steer_error

    async def submit(self, text, *, task_id=None):
        self.submitted += 1
        return {"task_id": task_id or "t1", "session_id": "oc1"}

    async def steer(self, task_id, reason):
        self.steers.append((task_id, reason))
        if self.steer_error is not None:
            raise self.steer_error
        return dict(self.steer_result)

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


def _stack(tmp_path, *, desktop=None, backend=None):
    store = TaskStore(tmp_path / "tasks.sqlite")
    journal = TaskJournal(store.db, path=tmp_path / "tasks.sqlite")
    journal.migrate()
    runtime = TaskRuntime(act=_no_act, journal=journal)
    backend = backend if backend is not None else Backend()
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


async def _started(tmp_path, *, desktop=None, backend=None):
    server, controller, runtime, backend = _stack(tmp_path, desktop=desktop, backend=backend)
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
            answer = await _client(server).pause("t1", revision=0)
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
            # A delivery steer admitted by the backend confirms the new plan:
            # the task runs again on the new revision.
            assert controller.states["t1"].status == RUNNING
            assert controller.states["t1"].plan_confirmed is True
            assert runtime.get("t1").revision == 1
            assert backend.steers and backend.steers[-1][1] == "sort by date"
            # An old revision cannot act any more; the new revision can.
            with pytest.raises(ActionRefused):
                await runtime.run_action("t1", 0, "act:mcp", ["click"], action_id="old-1")
            out = await _client(server).act(["click"])
            assert out == ["click (ok)"]
            assert controller.journal.actions("t1")[-1]["revision"] == 1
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
                await _client(server).resume("t1", revision=0)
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
            await _client(server).pause("t1", revision=0)
            # A last action whose result is not known blocks the resume: the
            # journal says `executing`, so nothing may run again.
            journal = controller.journal
            journal.record_prepared("a0", "t1", 0, "act:click", None, {"count": 1})
            journal.mark_executing("a0")
            with pytest.raises(ActionRefused):
                await _client(server).resume("t1", revision=0)
            assert backend.resumes == []
            journal.mark_unknown("a0", "interrupted")
            with pytest.raises(ActionRefused):
                await _client(server).resume("t1", revision=0)
            assert backend.resumes == []
            # The same window, but the target was switched: still refused.
            journal.mark_verified("a0", {"done": True})
            state.scope.window = _Identity("inst:0x2:7")
            with pytest.raises(ActionRefused):
                await _client(server).resume("t1", revision=0)
            assert backend.resumes == []
            # Back on the window the pause was taken on, last action verified:
            # now the controller resumes.
            state.scope.window = _Identity(WINDOW)
            answer = await _client(server).resume("t1", revision=0)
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
            answer = await _client(server).cancel("t1", revision=0)
            assert answer["phase"] == "cancelled"
            # A stopped task is not controlled again: the entry refuses.
            with pytest.raises(ActionRefused):
                await _client(server).pause("t1", revision=0)
            with pytest.raises(NoActiveTask):
                await _client(server).cancel("nope", revision=0)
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
            await _client(server).pause("t1", revision=0)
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

    # Bound to one window: a different target never reuses the old annotation.
    switched = _desktop_state(refs=[_ref(_entity_id())])
    follow = EntityFollow(switched, clock=_Clock())
    annotation = follow.subscribe(_entity_id(), "t1")
    switched.scope.window = _Identity("inst:0x9:7")
    entry = follow.resolve_one(annotation, force=True)
    assert entry["status"] == "remove" and entry["reason"] == "target_changed"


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


# --------------------------------------------------------------- R4 gaps


def test_control_ops_require_and_revalidate_the_current_revision(tmp_path):
    async def go():
        server, controller, runtime, backend = await _started(tmp_path)
        try:
            client = _client(server)
            # Every state-changing op requires the revision the caller saw.
            for op in ("pause", "resume", "cancel"):
                with pytest.raises(PermissionDenied):
                    await client._call(op, task_id="t1")
            # Stale revisions are refused without touching controller state.
            with pytest.raises(StaleRevision):
                await client.pause("t1", revision=4)
            with pytest.raises(StaleRevision):
                await client.cancel("t1", revision=4)
            assert controller.states["t1"].status == RUNNING
            assert backend.interrupts == []
            # stop_speaking is task-scoped: revision optional, checked if sent.
            answer = await client.stop_speaking("t1")
            assert answer["accepted"] is True
            with pytest.raises(StaleRevision):
                await client._call("stop_speaking", task_id="t1", revision=9)
            # After an applied update the task is at revision 1: revision 0
            # is stale for every control op.
            updated = await client.update("t1", revision=0, instruction="sort by date")
            assert updated["revision"] == 1
            with pytest.raises(StaleRevision):
                await client.pause("t1", revision=0)
            with pytest.raises(StaleRevision):
                await client.cancel("t1", revision=0)
            assert controller.states["t1"].status == RUNNING
            assert controller.states["t1"].revision == 1
        finally:
            await server.stop()

    asyncio.run(go())


def test_update_queued_stays_updating_and_never_resumes_the_old_plan(tmp_path):
    async def go():
        backend = Backend(steer_result={"applied": False, "status": "queued"})
        server, controller, runtime, _ = await _started(tmp_path, backend=backend)
        try:
            client = _client(server)
            answer = await client.update("t1", revision=0, instruction="sort by date")
            assert answer["accepted"] is True
            assert answer["revision"] == 1
            assert answer["phase"] == UPDATING
            assert controller.states["t1"].status == UPDATING
            assert controller.states["t1"].plan_confirmed is False
            # Frozen at the new revision: neither old nor new plan may write.
            with pytest.raises(ActionRefused):
                await client.act(["click"])
            with pytest.raises(ActionRefused):
                await runtime.run_action("t1", 0, "act:mcp", ["click"], action_id="old-1")
            with pytest.raises(ActionRefused):
                await runtime.run_action("t1", 1, "act:mcp", ["click"], action_id="new-1")
            assert backend.steers
        finally:
            await server.stop()

    asyncio.run(go())


def test_update_failed_steer_pauses_with_the_reason(tmp_path):
    async def go():
        backend = Backend(steer_error=RuntimeError("server refused steer"))
        server, controller, runtime, _ = await _started(tmp_path, backend=backend)
        try:
            client = _client(server)
            answer = await client.update("t1", revision=0, instruction="sort by date")
            assert answer["accepted"] is True
            assert answer["revision"] == 1
            assert answer["phase"] == PAUSED
            state = controller.states["t1"]
            assert state.status == PAUSED and state.plan_confirmed is False
            assert any("server refused steer" in error for error in state.errors)
            with pytest.raises(ActionRefused):
                await client.act(["click"])
            with pytest.raises(ActionRefused):
                await runtime.run_action("t1", 1, "act:mcp", ["click"], action_id="new-1")
            # The task is paused at revision 1; revision 0 is still stale.
            with pytest.raises(StaleRevision):
                await client.pause("t1", revision=0)
        finally:
            await server.stop()

    asyncio.run(go())


def test_update_after_pause_applied_resumes_on_the_new_revision(tmp_path):
    async def go():
        server, controller, runtime, backend = await _started(tmp_path)
        try:
            client = _client(server)
            paused = await client.pause("t1", revision=0)
            assert paused["phase"] == PAUSED
            updated = await client.update("t1", revision=0, instruction="skip type B")
            assert updated["accepted"] is True
            assert updated["phase"] == RUNNING
            assert updated["revision"] == 1
            with pytest.raises(ActionRefused):
                await runtime.run_action("t1", 0, "act:mcp", ["click"], action_id="old-0")
            out = await client.act(["click"])
            assert out == ["click (ok)"]
            assert controller.journal.actions("t1")[-1]["revision"] == 1
        finally:
            await server.stop()

    asyncio.run(go())


def test_resume_ignores_client_claimed_verification(tmp_path):
    async def go():
        state = _desktop_state()
        server, controller, runtime, backend = await _started(tmp_path, desktop=state)
        try:
            client = _client(server)
            await client.pause("t1", revision=0)
            journal = controller.journal
            journal.record_prepared("a0", "t1", 0, "act:click", None, {"count": 1})
            journal.mark_executing("a0")
            # Straight to the wire with the claims a dishonest client would send.
            with pytest.raises(ActionRefused):
                await client._call(
                    "resume",
                    task_id="t1",
                    revision=0,
                    target_ok=True,
                    last_action_ok=True,
                    evidence={"done": True},
                )
            assert controller.states["t1"].status == PAUSED
            assert backend.resumes == []
        finally:
            await server.stop()

    asyncio.run(go())


def test_watch_delivers_incremental_follow_and_desktop_events(tmp_path):
    async def go():
        state = _desktop_state(refs=[_ref(_entity_id())])
        server, controller, *_ = await _started(tmp_path, desktop=state)
        try:
            client = _client(server)
            subscribed = await client.subscribe(entity_id=_entity_id(), task_id="t1", label="Save")
            assert subscribed["status"] == "upsert"
            assert subscribed["rect"] == [10, 20, 30, 12]
            assert subscribed["space"] == "table" and subscribed["window"] == WINDOW
            status = await client.status(task_id="t1")
            target = status["target"]
            assert target["valid"] is True
            assert target["annotation_id"] == subscribed["annotation_id"]
            assert target["label"].lower() == "save"
            assert target["label"] != target["window"]
            first = await client.watch(since=0)
            base = first["seq"]
            follow = [event for event in first["events"] if event.get("kind") == "follow"]
            assert follow and follow[-1]["annotation_id"] == subscribed["annotation_id"]
            assert follow[-1]["status"] == "upsert" and follow[-1]["rect"] == [10, 20, 30, 12]
            assert follow[-1]["space"] == "table" and follow[-1]["window"] == WINDOW
            assert follow[-1]["desktop_revision"] == 0
            # Nothing changed: a later poll emits no duplicate event.
            quiet = await client.watch(since=base)
            assert quiet["events"] == [] and quiet["seq"] == base

            # The control moved and the desktop advanced: both are delivered.
            state.refs = [_ref(_entity_id(), rect=(20, 25, 30, 12))]
            state.desktop_revision += 1
            state.frame_seq += 2
            moved = await client.watch(since=base)
            desktop = [event for event in moved["events"] if event.get("kind") == "desktop"]
            assert desktop and desktop[-1]["window"] == WINDOW
            assert desktop[-1]["revision"] == 1 and desktop[-1]["frame_seq"] == 2
            follow = [event for event in moved["events"] if event.get("kind") == "follow"]
            assert follow and follow[-1]["status"] == "upsert"
            assert follow[-1]["rect"] == [20, 25, 30, 12]
            moved_seq = moved["seq"]

            # Gone: the stale rect is removed, not kept.
            state.refs = []
            state.desktop_revision += 1
            gone = await client.watch(since=moved_seq)
            follow = [event for event in gone["events"] if event.get("kind") == "follow"]
            assert follow and follow[-1]["status"] == "remove"
            assert follow[-1]["rect"] is None and follow[-1]["reason"] == "gone"
            gone_seq = gone["seq"]

            # Target revoked: desktop unauthorized + follow removal.
            state.revoke()
            assert state.refs == [] and state.scope is None
            revoked = await client.watch(since=gone_seq)
            desktop = [event for event in revoked["events"] if event.get("kind") == "desktop"]
            assert desktop and desktop[-1]["authorized"] is False
            follow = [event for event in revoked["events"] if event.get("kind") == "follow"]
            assert follow and follow[-1]["status"] == "remove"
            assert follow[-1]["reason"] == "no target authorized"
            revoked_seq = revoked["seq"]

            # Unsubscribe returns the removal and watch delivers it too.
            removal = await client.unsubscribe(subscribed["annotation_id"])
            assert removal["removed"] is True and removal["status"] == "remove"
            assert removal["reason"] == "unsubscribed"
            after = await client.watch(since=revoked_seq)
            follow = [event for event in after["events"] if event.get("kind") == "follow"]
            assert follow and follow[-1]["status"] == "remove"
            assert follow[-1]["annotation_id"] == subscribed["annotation_id"]
            assert follow[-1]["reason"] == "unsubscribed"
        finally:
            await server.stop()

    asyncio.run(go())


def test_watch_follows_real_subscriber_tables(tmp_path):
    async def go():
        state = _desktop_state(refs=[])
        server, controller, *_ = await _started(tmp_path, desktop=state)
        try:
            client = _client(server)
            subscriber = DesktopStateSubscriber(state)
            # Subscribed before the control exists: honest removal, no rect.
            subscribed = await client.subscribe(entity_id=_entity_id(), task_id="t1", label="Save")
            assert subscribed["status"] == "remove" and subscribed["reason"] == "gone"
            base = (await client.watch(since=0))["seq"]
            # A real element table arrives through the subscriber.
            subscriber.on_table(
                ElementTable(
                    table="tbl-1",
                    frame_seq=1,
                    width=800,
                    height=600,
                    elements={
                        1: {
                            "role": "button",
                            "name": "Save",
                            "id": "save",
                            "path": "form",
                            "x": 100,
                            "y": 50,
                            "w": 88,
                            "h": 32,
                        }
                    },
                )
            )
            later = await client.watch(since=base)
            follow = [event for event in later["events"] if event.get("kind") == "follow"]
            assert follow and follow[-1]["status"] == "upsert"
            assert follow[-1]["rect"] == [100, 50, 88, 32]
            assert follow[-1]["space"] == "table" and follow[-1]["window"] == WINDOW
            assert follow[-1]["desktop_revision"] == 1
            desktop = [event for event in later["events"] if event.get("kind") == "desktop"]
            assert desktop and desktop[-1]["revision"] == 1 and desktop[-1]["frame_seq"] == 1
            assert desktop[-1]["window"] == WINDOW
        finally:
            await server.stop()

    asyncio.run(go())


def test_subscribe_rejects_an_unknown_task_and_resolve_returns_entries(tmp_path):
    async def go():
        state = _desktop_state(refs=[_ref(_entity_id())])
        server, *_ = await _started(tmp_path, desktop=state)
        try:
            client = _client(server)
            with pytest.raises(NoActiveTask):
                await client.subscribe(entity_id=_entity_id(), task_id="missing")
            with pytest.raises(PermissionDenied):
                await client.subscribe(entity_id="   ", task_id="t1")
            subscribed = await client.subscribe(entity_id=_entity_id(), task_id="t1")
            resolved = await client.resolve("t1")
            assert resolved["task_id"] == "t1"
            assert [entry["annotation_id"] for entry in resolved["entities"]] == [subscribed["annotation_id"]]
            assert resolved["entities"][0]["status"] == "upsert"
        finally:
            await server.stop()

    asyncio.run(go())

def test_observe_carries_the_authorized_desktop_controls(tmp_path):
    async def go():
        server, *_ = _stack(tmp_path)

        class Session:
            async def call(self, op, **args):
                return {"jpeg": "abc", "seq": 1}

        server.session = Session()
        out = await server._session_call("observe")
        assert out["jpeg"] == "abc"
        assert out["desktop_state"] == {"status": "unavailable"}

        from aivela.desktop_state import AppIdentity, Scope, WindowIdentity

        state = DesktopState()
        server.desktop_state = state
        scope = Scope(AppIdentity(10, 20), WindowIdentity("inst", 1, 0), "t1")
        subscriber = DesktopStateSubscriber(state, scope=scope)
        subscriber.on_table(
            ElementTable(
                table="tb1",
                frame_seq=1,
                width=440,
                height=200,
                elements={1: {"n": 1, "role": "button", "title": "Save", "x": 100, "y": 80, "w": 80, "h": 30, "enabled": True}},
            )
        )
        out = await server._session_call("observe")
        controls = out["desktop_state"]["controls"]
        assert len(controls) == 1
        assert controls[0]["n"] == 1
        assert controls[0]["role"] == "button" and controls[0]["name"] == "Save"
        assert controls[0]["entity_id"].startswith("|button#") or controls[0]["entity_id"].startswith("|button:")
        assert controls[0]["rect"] == [100, 80, 80, 30]

    asyncio.run(go())

def test_status_exposes_run_view_metadata_and_steps(tmp_path):
    async def go():
        server, controller, runtime, backend = await _started(tmp_path)
        try:
            client = _client(server)
            await controller.confirm_plan("t1", True)
            out = await client.act(["click"])
            assert out == ["click (ok)"]
            view = await client.status(task_id="t1")
            task = view["task"]
            assert task["id"] == "t1" and task["phase"] == RUNNING
            assert isinstance(task["started_at"], float) and task["started_at"] > 0
            assert "result_summary" in task and "last_error" in task
            assert task["finished_at"] is None
            steps = view["steps"]
            assert steps and steps[-1]["operation"] == "act:mcp"
            assert steps[-1]["status"] == "succeeded"
            assert steps[-1]["evidence"]["result_count"] == 1
            await client.cancel("t1", revision=0)
            done = await client.status(task_id="t1")
            assert done["task"]["phase"] == "cancelled"
            assert done["task"]["finished_at"] is not None
            assert done["task"]["result_summary"] == "Cancelled"
        finally:
            await server.stop()

    asyncio.run(go())
