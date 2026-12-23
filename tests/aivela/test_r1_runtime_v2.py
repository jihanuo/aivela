"""V2-R1 runtime integration tests: immutable write attempts, write gate,
presentation watch stream, annotate tool policy and write-ahead journal."""

from __future__ import annotations

import asyncio
import json
import os
import types

import pytest

from aivela.integration.bootstrap import Settings, bootstrap
from aivela.integration.mcp import (
    STRUCTURED_TOOLS,
    PermissionDenied,
    RestrictedBridge,
    ToolPolicy,
)
from aivela.integration.production import (
    RuntimeHook,
    _RuntimeSlot,
    _window_filter_for,
)
from aivela.integration.selflock import ActiveWriteBindings, TaskRuntime
from aivela.integration.task_control import TaskControlClient, TaskControlServer
from aivela.tasks.actions import ActionRefused, NoActiveTask
from aivela.tasks.controller import PAUSED, RUNNING, UPDATING, ControlState, TaskController
from aivela.tasks.journal import TaskJournal
from freefall.computer_use.contracts import (
    DriverCapabilities,
    SnapshotHandle,
    WindowInfo,
    WindowKey,
    WindowObservation,
)
from freefall.computer_use.gateway import ComputerUseGateway, TaskContext
from freefall.computer_use.presentation import PresentationHub
from freefall.tasks import TaskStore

ORIGIN = "s_app"


class Backend:
    def __init__(self):
        self.resumes = []
        self.steers = []
        self.interrupts = []

    async def submit(self, text, *, task_id=None):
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


async def _no_act(lines):
    return [f"{line} (ok)" for line in lines]


def _controller(tmp_path, *, backend=None):
    store = TaskStore(tmp_path / "tasks.sqlite")
    journal = TaskJournal(store.db, path=tmp_path / "tasks.sqlite")
    journal.migrate()
    runtime = TaskRuntime(act=_no_act, journal=journal)
    backend = backend or Backend()
    bindings = ActiveWriteBindings()
    controller = TaskController(backend, runtime, journal, bindings=bindings, origin=ORIGIN)
    return controller, runtime, journal, bindings, backend


# ------------------------------------------------------------------ bindings


def test_write_bindings_create_immutable_attempts_and_freeze():
    bindings = ActiveWriteBindings()
    b1 = bindings.bind(ORIGIN, "t1", 0)
    assert b1.attempt_id and bindings.is_current(ORIGIN, "t1", 0, attempt_id=b1.attempt_id)
    assert bindings.active(ORIGIN) == ("t1", 0)
    bindings.freeze("t1")
    assert bindings.binding(ORIGIN).frozen is True
    assert not bindings.is_current(ORIGIN, "t1", 0, attempt_id=b1.attempt_id)
    # Rebinding (confirm/resume) creates a fresh attempt; the old one never returns.
    b2 = bindings.bind(ORIGIN, "t1", 1)
    assert b2.attempt_id != b1.attempt_id
    assert not bindings.is_current(ORIGIN, "t1", 1, attempt_id=b1.attempt_id)
    assert bindings.is_current(ORIGIN, "t1", 1, attempt_id=b2.attempt_id)
    bindings.release("t1")
    assert bindings.active(ORIGIN) is None and bindings.binding(ORIGIN) is None


def test_controller_pause_update_resume_fence_attempts(tmp_path):
    async def go():
        controller, runtime, journal, bindings, backend = _controller(tmp_path)
        ended = []
        controller.on_terminal = ended.append
        await controller.start("fill", task_id="t1")
        a1 = bindings.binding(ORIGIN).attempt_id
        assert bindings.is_current(ORIGIN, "t1", 0, attempt_id=a1)

        # Pause withdraws the attempt before any further write can dispatch.
        snap = await controller.pause("t1")
        assert snap["status"] == PAUSED
        assert bindings.binding(ORIGIN).frozen is True
        assert not bindings.is_current(ORIGIN, "t1", 0, attempt_id=a1)

        # Resume verifies and creates a new attempt (same revision, new attempt id).
        snap = await controller.resume("t1", target_ok=True, last_action_ok=True)
        assert snap["resumed"] is True and snap["status"] == RUNNING
        a2 = bindings.binding(ORIGIN).attempt_id
        assert a2 != a1 and bindings.is_current(ORIGIN, "t1", 0, attempt_id=a2)

        # Update freezes the old attempt and bumps the revision; it stays
        # frozen (no new binding) until the new plan is confirmed.
        snap = await controller.update("t1", {"lang": "en"}, "change to English")
        assert snap["status"] == UPDATING and snap["revision"] == 1
        assert bindings.binding(ORIGIN).frozen is True
        assert not bindings.is_current(ORIGIN, "t1", 1, attempt_id=a2)
        snap = await controller.confirm_plan("t1", True)
        assert snap["status"] == RUNNING
        a3 = bindings.binding(ORIGIN).attempt_id
        assert a3 != a2 and bindings.is_current(ORIGIN, "t1", 1, attempt_id=a3)
        assert not bindings.is_current(ORIGIN, "t1", 0, attempt_id=a3)

        # Terminal state releases the binding and calls the terminal hook.
        await controller.stop("t1")
        assert bindings.active(ORIGIN) is None
        assert ended == ["t1"]

    asyncio.run(go())


# ------------------------------------------------------------------ write gate


def test_production_authorize_write_modes_attempts_and_status():
    hook = RuntimeHook(cfg=None)
    bindings = ActiveWriteBindings()
    tasks = TaskRuntime(act=_no_act)
    tasks.register("t1", "oc1")
    state = ControlState("t1", status=RUNNING, plan_confirmed=True)
    session = types.SimpleNamespace(
        owner=True, closed=False, id=ORIGIN, mode="background", target_app="notepad", consent=False
    )
    runtime = types.SimpleNamespace(
        controller=types.SimpleNamespace(states={"t1": state}),
        tasks=tasks,
        active_bindings=bindings,
    )
    slot = _RuntimeSlot(generation=1, session=session, session_id=ORIGIN)
    slot.runtime = runtime
    slot.holder["runtime"] = runtime
    hook._active = slot
    gate = hook._make_authorize_write(slot)
    binding = bindings.bind(ORIGIN, "t1", 0)
    ctx = TaskContext("t1", 0, origin=ORIGIN, attempt_id=binding.attempt_id, scope_generation=0)
    assert gate(ctx) is True

    # Wrong / missing attempt, stale revision, frozen binding: no write.
    assert gate(TaskContext("t1", 0, origin=ORIGIN, attempt_id="att-old", scope_generation=0)) is False
    assert gate(TaskContext("t1", 1, origin=ORIGIN, attempt_id=binding.attempt_id, scope_generation=0)) is False
    bindings.freeze("t1")
    assert gate(ctx) is False
    binding = bindings.bind(ORIGIN, "t1", 0)
    ctx = TaskContext("t1", 0, origin=ORIGIN, attempt_id=binding.attempt_id, scope_generation=0)

    # Modes: dry-run/guide read-only; background needs a bound target app;
    # drive needs explicit consent.
    for mode, target, consent, expected in (
        ("dry-run", "notepad", True, False),
        ("guide", "notepad", True, False),
        ("background", "", False, False),
        ("background", "notepad", False, True),
        ("drive", "", False, False),
        ("drive", "", True, True),
    ):
        session.mode, session.target_app, session.consent = mode, target, consent
        assert gate(ctx) is expected, (mode, target, consent)

    # Phase / plan / owner / replacement gates.
    session.mode, session.target_app, session.consent = "background", "notepad", False
    state.status = PAUSED
    assert gate(ctx) is False
    state.status = RUNNING
    state.plan_confirmed = False
    assert gate(ctx) is False
    state.plan_confirmed = True
    session.owner = False
    assert gate(ctx) is False
    session.owner = True
    slot.revocation_reason = "closed"
    assert gate(ctx) is False


def _win(pid, app, title="x"):
    return WindowInfo(
        key=WindowKey("windows", "1", pid, "100", f"hwnd-{pid}-{app}", 1),
        title=title,
        app_name=app,
    )


def test_window_filter_excludes_product_shells_driver_and_own_pid():
    session = types.SimpleNamespace(target_app="notepad")
    allowed = _window_filter_for(session)
    assert allowed(_win(1234, "Notepad.exe", "test.txt - Notepad")) is True
    assert allowed(_win(1234, "notepadhelper.exe", "nope")) is False
    assert allowed(_win(1234, "ApplicationFrameHost.exe", "Notepad settings")) is True
    for app in ("aivela.exe", "freefall.exe", "cua-driver.exe", "cua-driver-uia.exe", "opencode.exe"):
        assert allowed(_win(1234, app, "anything")) is False, app
    assert allowed(_win(os.getpid(), "Notepad.exe", "x")) is False
    other = types.SimpleNamespace(target_app="")
    everyone = _window_filter_for(other)
    assert everyone(_win(1234, "chrome.exe", "page")) is True
    assert everyone(_win(9999, "aivela.exe", "Aivela Floating")) is False
    assert everyone(types.SimpleNamespace(key=None, app_name="x.exe", title="Aivela Overlay")) is False


# ------------------------------------------------------------------ task control


class _EnvStub:
    def __init__(self):
        self.scope_generation = 0
        self.desktop_revision = 0
        self.windows = {}
        self.active_window = None

    def window_index(self):
        return []


class StubGateway:
    def __init__(self):
        self.calls = []
        self.env = _EnvStub()
        self.presentation = PresentationHub(scope_generation=0)

    async def act(self, ctx, **kw):
        self.calls.append(("act", ctx, kw))
        return {"status": "verified"}

    async def batch(self, ctx, **kw):
        self.calls.append(("batch", ctx, kw))
        return {"status": "completed"}

    async def observe(self, ctx, **kw):
        self.calls.append(("observe", ctx, kw))
        return {"status": "ok", "task_view": {"window_status": "fresh", "controls": []}}

    async def list_windows(self, ctx):
        self.calls.append(("list_windows", ctx, {}))
        return {"status": "ok", "windows": [{"window_id": "win_001", "status": "fresh"}]}

    async def annotate(self, ctx, **kw):
        self.calls.append(("annotate", ctx, kw))
        return {"status": "ok", "op": kw.get("op") or "upsert"}


def test_task_control_binds_attempt_and_refuses_frozen_writes(tmp_path):
    async def go():
        store = TaskStore(tmp_path / "tasks.sqlite")
        journal = TaskJournal(store.db, path=tmp_path / "tasks.sqlite")
        journal.migrate()
        runtime = TaskRuntime(act=_no_act, journal=journal)
        backend = Backend()
        bindings = ActiveWriteBindings()
        controller = TaskController(backend, runtime, journal, bindings=bindings, origin=ORIGIN)
        gateway = StubGateway()
        server = TaskControlServer(
            runtime, session=Session(), bindings=bindings, expected_session=ORIGIN,
            controller=controller, computer_use=gateway,
        )
        await server.start()
        try:
            await controller.start("do", task_id="t1")
            client = TaskControlClient("127.0.0.1", server.port, server.token, ORIGIN)
            await client.desktop_call("desktop_act", {"action": "invoke", "entity_id": "el_1", "expected_state_revision": 0})
            op, ctx, _ = gateway.calls[-1]
            attempt1 = bindings.binding(ORIGIN).attempt_id
            assert op == "act" and ctx.attempt_id == attempt1 and ctx.scope_generation == 0
            # Annotate is accepted for the same bound attempt.
            out = await client.desktop_call("desktop_annotate", {"entity_id": "el_1", "label": "here"})
            assert out["status"] == "ok" and gateway.calls[-1][1].attempt_id == attempt1

            # Pause freezes writes; reads stay available.
            paused = await client.pause("t1", 0)
            assert paused["accepted"] is True
            assert bindings.binding(ORIGIN).frozen is True
            with pytest.raises(ActionRefused):
                await client.desktop_call("desktop_act", {"action": "invoke", "entity_id": "el_1"})
            await client.desktop_call("desktop_observe", {"window_id": "win_001"})
            assert gateway.calls[-1][0] == "observe"

            # Resume verifies the structured desktop and binds a fresh attempt.
            resumed = await client.resume("t1", 0)
            assert resumed["accepted"] is True and resumed["phase"] == RUNNING
            attempt2 = bindings.binding(ORIGIN).attempt_id
            assert attempt2 != attempt1
            await client.desktop_call("desktop_act", {"action": "invoke", "entity_id": "el_1"})
            assert gateway.calls[-1][1].attempt_id == attempt2
        finally:
            await server.stop()

    asyncio.run(go())


def test_task_control_watch_streams_presentation_and_status(tmp_path):
    async def go():
        store = TaskStore(tmp_path / "tasks.sqlite")
        journal = TaskJournal(store.db, path=tmp_path / "tasks.sqlite")
        journal.migrate()
        runtime = TaskRuntime(act=_no_act, journal=journal)
        controller = TaskController(Backend(), runtime, journal, bindings=ActiveWriteBindings(), origin=ORIGIN)
        gateway = StubGateway()
        server = TaskControlServer(
            runtime, session=Session(), bindings=controller.bindings, expected_session=ORIGIN,
            controller=controller, computer_use=gateway,
        )
        await server.start()
        try:
            await controller.start("do", task_id="t1")
            client = TaskControlClient("127.0.0.1", server.port, server.token, ORIGIN)
            status = await client.status("t1")
            assert status["capabilities"]["computer_use"] is True
            assert status["computer_use"]["enabled"] is True
            watch0 = await client.watch(since=0)
            # Trusted presentation events published by the gateway hub reach watch.
            gateway.presentation.action_started(
                task_id="t1", task_revision=0, action_id="act_1", action="set_value",
                entity_id="el_1", window_id="win_001", state_revision=3, frame=(10, 20, 100, 30),
            )
            gateway.presentation.task_phase(task_id="t1", task_revision=0, phase="paused")
            since = int(watch0.get("seq") or 0)
            watch1 = await client._call("watch", since=since)
            kinds = [e.get("kind") for e in watch1["events"]]
            assert "action.started" in kinds and "task.phase" in kinds
            started = next(e for e in watch1["events"] if e.get("kind") == "action.started")
            assert started["presentation"]["target"]["rect"] == {"x": 10, "y": 20, "w": 100, "h": 30}
            assert started["presentation"]["presentation"]["label"] == "正在填写"
            # Structured state events also enter watch when desktop_revision changes.
            since = int(watch1.get("seq") or 0)
            gateway.env.desktop_revision = 2
            watch2 = await client._call("watch", since=since)
            assert any(e.get("kind") == "computer_use" for e in watch2["events"])
        finally:
            await server.stop()

    asyncio.run(go())


def test_mcp_policy_accepts_desktop_annotate_and_rejects_bad_values():
    policy = ToolPolicy(structured=True)
    assert "desktop_annotate" in STRUCTURED_TOOLS and "desktop_annotate" in policy.registered()
    policy.validate("desktop_annotate", {"entity_id": "el_1", "label": "check this", "style": "warning",
                                          "kind": "arrow", "follow": True, "ttl_ms": 3000})
    policy.validate("desktop_annotate", {"op": "remove", "annotation_id": "ann-1"})
    policy.validate("desktop_annotate", {"op": "clear"})
    for bad in (
        {"entity_id": "el_1", "kind": "confirm"},
        {"entity_id": "el_1", "style": "confirm"},
        {"entity_id": "el_1", "label": "x" * 241},
        {"entity_id": "el_1", "ttl_ms": 99999},
        {"entity_id": "el_1", "window_id": "win_001"},
        {"entity_id": "el_1", "task_id": "t1"},
        {},
    ):
        with pytest.raises(PermissionDenied):
            policy.validate("desktop_annotate", bad)


# ------------------------------------------------------------------ bootstrap + journal


class _MiniDriver:
    def __init__(self):
        self.generation = "mini-r1-1"
        self.capabilities = DriverCapabilities(
            structured=True, background=True, verification="readback", backend="mini"
        )
        self.snap = 0
        self.rev = 1
        self.invokes = 0
        self.value = ""
        self.started = False
        self.closed = False

    async def start(self):
        self.started = True

    async def close(self):
        self.closed = True

    async def list_windows(self, scope=None):
        return [
            WindowInfo(
                key=WindowKey("windows", "1", 4242, "100", "101", 1),
                title="Notes - Notepad", app_name="Notepad.exe", bounds=(0, 0, 500, 400),
                is_on_screen=True, z_index=1,
            )
        ]

    async def observe_window(self, window, **kwargs):
        self.snap += 1
        elements = [
            {
                "row": 0, "element_token": f"s{self.snap:08x}:0", "role": "Document",
                "name": "Editor", "automation_id": "Doc", "enabled": True, "selected": None,
                "actions": ["set_value", "text", "scroll"], "frame": (10, 10, 200, 100),
                "depth": 1, "parent_row": None, "value": self.value, "secure": False,
            }
        ]
        return WindowObservation(
            handle=SnapshotHandle("mini", self.generation, window, f"s{self.snap:08x}", self.rev),
            sampled_monotonic_ns=__import__("time").monotonic_ns(),
            completeness="complete", elements=elements, source="mini",
            total_elements=1, returned_elements=1,
        )

    async def invoke(self, window, target, action, args, *, preconditions=None, session=None):
        pre = preconditions or {}
        if pre.get("tree_revision") != self.rev:
            from freefall.computer_use.contracts import StaleState

            raise StaleState("tree changed")
        self.invokes += 1
        if action == "set_value":
            self.value = str(args.get("value", ""))
            self.rev += 1
        return {"ok": True, "status": "sent"}

    async def verify(self, window, expect, **kwargs):
        return {"status": "unknown"}


def test_bootstrap_structured_write_ahead_journal_and_failure_blocks_write(tmp_path):
    async def go():
        driver = _MiniDriver()
        store = TaskStore(tmp_path / "tasks.sqlite")
        settings = Settings(planner_backend="native", computer_use="structured")
        rt = await bootstrap(
            settings, task_store=store, computer_use_driver=driver,
            authorize=lambda t, r: True,
        )
        try:
            assert rt.computer_use is not None and rt.journal is not None
            rt.journal.bind_session("t1", "opencode", "s1", "running", 0)
            gw = rt.computer_use
            ctx = TaskContext("t1", 0, origin="s_app", attempt_id="att-1", scope_generation=0)
            lw = await gw.list_windows(ctx)
            wid = lw["windows"][0]["window_id"]
            view = await gw.observe(ctx, window_id=wid)
            doc = next(c for c in view["task_view"]["controls"] if c["role"] == "Document")
            res = await gw.act(
                ctx, action="set_value", entity_id=doc["entity_id"], args={"value": "hello"},
                expected_state_revision=view["task_view"]["state_revision"],
                verify={"field": "value", "equals": "hello"},
            )
            assert res["status"] == "verified"
            rows = rt.journal.actions("t1")
            assert rows and rows[-1]["status"] == "verified"
            assert rows[-1]["operation"] == "desktop:set_value"
            # Journal failure at the prepare boundary forbids the write entirely.
            before = driver.invokes
            rt.journal.record_prepared = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db locked"))
            view = await gw.observe(ctx, window_id=wid)
            doc = next(c for c in view["task_view"]["controls"] if c["role"] == "Document")
            res = await gw.act(
                ctx, action="set_value", entity_id=doc["entity_id"], args={"value": "nope"},
                expected_state_revision=view["task_view"]["state_revision"],
                verify={"field": "value", "equals": "nope"},
            )
            assert res["status"] == "refused" and "journal unavailable" in res["reason"]
            assert driver.invokes == before
        finally:
            await rt.close()
        assert driver.closed is True

    asyncio.run(go())

def test_stop_without_local_hop_and_production_stop_wrapper(tmp_path):
    calls: list[str] = []

    async def go():
        controller, runtime, journal, bindings, backend = _controller(tmp_path)
        controller.local_stop = lambda task_id: calls.append("local")
        await controller.start("fill", task_id="t1")
        await controller.stop("t1", local=False)
        assert "local" not in calls

        class Gateway:
            stopped: list[str] = []

            def emergency_stop(self, reason="stopped"):
                self.stopped.append(reason)

        class Session:
            def __init__(self):
                self.stopped = 0

            async def stop(self, notify=True):
                self.stopped += 1

        hook = RuntimeHook(cfg=None)
        gateway = Gateway()
        rt = types.SimpleNamespace(computer_use=gateway, controller=controller)
        session = Session()
        slot = _RuntimeSlot(generation=1, session=session, session_id=ORIGIN)
        hook._install_stop_wrapper(slot, rt, session)
        await session.stop()
        assert gateway.stopped == ["stopped by the user"]
        assert session.stopped == 1
        assert controller.states["t1"].status == "stopped"

    asyncio.run(go())


def test_mcp_policy_accepts_browser_open_and_rejects_bad_args():
    from aivela.integration.mcp import PermissionDenied, ToolPolicy

    policy = ToolPolicy(structured=True)
    assert "desktop_browser_open" in STRUCTURED_TOOLS and "desktop_browser_open" in policy.registered()
    policy.validate("desktop_browser_open", {"url": "http://127.0.0.1:8000/form.html"})
    policy.validate("desktop_browser_open", {"url": "http://localhost:8000/"})
    for bad in ({}, {"url": ""}, {"url": "x" * 501}, {"url": 123}, {"url": "http://127.0.0.1/", "task_id": "t1"}):
        with pytest.raises(PermissionDenied):
            policy.validate("desktop_browser_open", bad)
