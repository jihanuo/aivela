"""R1: the real runtime assembled by bootstrap — injection, one submission
path, element tables into DesktopState, real backend events into the
controller, the required close order, restart options and the UI switches."""

import asyncio
import importlib
from types import SimpleNamespace

from aivela.desktop_state import (
    AppIdentity,
    DesktopState,
    DesktopStateSubscriber,
    Scope,
    WindowIdentity,
    desktop_resolve,
)
from aivela.desktop_state.subscriber import element_table_payload
from aivela.integration.bootstrap import Runtime, Settings, bootstrap, build_recovery_plan
from aivela.integration.event_bridge import BackendEventBridge
from aivela.integration.selflock import TaskRuntime
from aivela.tasks.controller import FAILED, PAUSED, PAUSING, RUNNING, ControlState, TaskController
from aivela.tasks.journal import TaskJournal
from aivela.tasks.recovery import Recovery
from freefall.elements import ElementStore, parse_table
from freefall.live.fake import FakeLiveBackend
from freefall.tasks import TaskStore

from opencode_fakes import FakeClient

APP = AppIdentity(4242, 1)
WIN = WindowIdentity("app", 100, 1)
TABLE = dict(
    table="t1",
    frame_seq=3,
    frame=[128, 96],
    elements=[dict(n=1, role="AXButton", title="Save", id="save", x=10, y=10, w=40, h=20)],
)


class ScriptedClient(FakeClient):
    """The fake server client plus the version check bootstrap performs."""

    def __init__(self):
        super().__init__()
        self.checked = None

    def check_version(self, health):
        self.checked = health


class Act:
    def __init__(self):
        self.calls = []

    async def __call__(self, lines):
        self.calls.append(list(lines))
        return {"ok": True}


class FakeSession:
    """The authenticated app Session surface bootstrap and act need."""

    def __init__(self):
        self.job = None
        self.calls = []
        self.elements = ElementStore()

    def turn_busy(self):
        return self.job is not None

    async def call(self, op, **kw):
        assert not self.turn_busy(), "the task must not park itself in Session.job"
        self.calls.append((op, kw))
        return [f"{line} (ok)" for line in kw.get("lines", [])]


async def eventually(predicate, timeout=1.5, interval=0.01):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return predicate()


def install_fake_opencode(monkeypatch, client):
    """Replace the child process and the HTTP client with offline stand-ins;
    the backend, controller, journal and bridge stay real."""
    boot = importlib.import_module("aivela.integration.bootstrap")

    class FakeServer:
        def __init__(self, config):
            self.config = config
            self.base_url = "http://127.0.0.1:9"
            self.password = "pw"
            self.proc = None
            self.starts = 0
            self.stops = 0

        async def start(self):
            self.starts += 1
            return None

        async def stop(self):
            self.stops += 1

    monkeypatch.setattr(boot, "OpenCodeServer", FakeServer)
    monkeypatch.setattr(boot, "OpenCodeClient", lambda base_url, password: client)
    return boot


def journal_for(tmp_path, name="tasks.sqlite"):
    store = TaskStore(tmp_path / name)
    journal = TaskJournal(store.db, path=tmp_path / name)
    journal.migrate()
    return journal, store


# --------------------------------------------------------------- 1. assembly


def test_bootstrap_assembles_the_real_runtime_and_one_submission_path(tmp_path, monkeypatch):
    async def run():
        exe = tmp_path / "opencode.exe"
        exe.write_bytes(b"MZ")
        client = ScriptedClient()
        boot = install_fake_opencode(monkeypatch, client)
        store = TaskStore(tmp_path / "tasks.sqlite")
        session = FakeSession()
        act = Act()
        scope = {"app": APP, "window": WIN, "task_id": "desk-task", "task_revision": 2}
        rt = await boot.bootstrap(
            Settings(
                planner_backend="opencode",
                desktop_state_enabled=True,
                task_control_enabled=True,
                opencode_bin=str(exe),
            ),
            task_store=store,
            session=session,
            act=act,
            scope=scope,
            live_backend=FakeLiveBackend(),
            resolver=None,
            decider=None,
            config_dir=tmp_path / "c",
            workdir=tmp_path / "w",
            data_dir=tmp_path / "d",
        )
        try:
            # Every piece exists, and the child was started exactly once.
            assert rt.server is not None and rt.server.starts == 1
            assert rt.client is client and rt.backend is not None
            assert rt.desktop_state is not None and rt.tasks is not None
            assert rt.controller is not None and rt.recovery is not None
            assert rt.live_agent is not None and rt.event_bridge is not None
            # The session's element tables flow through the one adapter.
            assert session.elements.subscriber is rt.table_subscriber
            assert rt.desktop_state.authorized and rt.desktop_state.scope.key()[2] == "desk-task"
            # The live delegate and the controller share backend/journal/runtime.
            delegate = rt.live_agent.delegate
            assert delegate.backend is rt.backend and delegate.journal is rt.journal
            assert delegate.runtime is rt.tasks and delegate.controller is rt.controller
            assert rt.controller.runtime is rt.tasks
            # A real element table reaches the structured state unchanged.
            session.elements.receive(dict(TABLE))
            state = rt.desktop_state.current()
            assert state["status"] == "ok" and state["controls"] == 1 and state["revision"] == 1
            assert desktop_resolve(rt.desktop_state, rt.desktop_state.refs[0].entity_id)["status"] == "found"
            # Delegation goes through the controller: one session, one mapping.
            result = await rt.live_agent.tool_task("delegate", text="write 3 records")
            task_id = result["task_id"]
            assert len(client.prompts) == 1 and len(client.sessions) == 1
            assert task_id in rt.controller.states and task_id in rt.tasks.tasks
            sid = rt.backend._state(task_id).session_id
            assert rt.tasks.get(task_id).session_id == sid
            assert rt.status()["current_task"] == task_id
            # The backend's real event iterator reaches the controller.
            client.emit(sid, "session.next.step.started", {"step": "1"})
            client.emit(sid, "session.idle")
            assert await eventually(lambda: rt.controller.states[task_id].status == "done")
            assert rt.event_bridge.delivered and rt.event_bridge.delivered[-1] == (task_id, "session.idle")
            # UI switches are plain data.
            status = rt.status()
            assert status["backend"] == "opencode" and status["connected"] is True
            assert status["desktop_state"]["enabled"] is True
            assert status["task_control"]["enabled"] is True and status["current_task"] is None
        finally:
            await rt.close()
        assert rt.event_bridge.running is False
        assert rt.server.stops == 1
        store.close()

    asyncio.run(run())


def test_a_caller_supplied_table_subscriber_is_attached(tmp_path):
    async def run():
        seen = []

        class Subscriber:
            def on_table(self, table):
                seen.append(table.table)

        session = FakeSession()
        rt = await bootstrap(
            Settings(desktop_state_enabled=True),
            session=session,
            table_subscriber=Subscriber(),
            scope={"app": APP, "window": WIN, "task_id": "t1"},
            config_dir=tmp_path / "c",
        )
        try:
            assert session.elements.subscriber is rt.table_subscriber
            session.elements.receive(dict(TABLE))
            assert seen == ["t1"]
        finally:
            await rt.close()

    asyncio.run(run())


def test_the_default_native_assembly_is_unchanged(tmp_path):
    async def run():
        rt = await bootstrap(Settings(), config_dir=tmp_path / "c", workdir=tmp_path / "w", data_dir=tmp_path / "d")
        try:
            assert rt.server is None and rt.backend is None and rt.tasks is None
            assert rt.desktop_state is None and rt.controller is None
            assert rt.live_agent is None and rt.event_bridge is None
        finally:
            await rt.close()

    asyncio.run(run())


# ------------------------------------------------------- 2. element subscriber


def test_the_subscriber_is_the_only_element_table_conversion():
    payload = element_table_payload(parse_table(dict(TABLE)))
    assert payload["table"] == "t1" and payload["frame"] == [128, 96]
    assert payload["elements"] == [dict(TABLE["elements"][0])]
    assert payload["elements"][0]["n"] == 1


def test_authorize_ingest_focus_and_revoke_over_announced_tables():
    state = DesktopState()
    sink = DesktopStateSubscriber(state, scope=Scope(APP, WIN, task_id="t1"))
    store = ElementStore(subscriber=sink)

    store.receive(dict(TABLE))
    assert state.authorized and state.table_id == "t1" and len(state.refs) == 1
    assert state.desktop_revision == 1
    entity = state.refs[0].entity_id
    assert desktop_resolve(state, entity)["status"] == "found"

    # An unchanged frame advance refreshes the observation, not the revision.
    store.receive({"table": "t1", "unchanged": True, "frame_seq": 4, "frame": [128, 96]})
    assert state.frame_seq == 4 and state.desktop_revision == 1 and state.observed_at is not None
    # A late older frame is refused by the state.
    sink.on_table(_older_table())
    assert state.frame_seq == 4 and state.refs[0].name == "Save"

    # Focus is a state change.
    state.set_focus(entity)
    assert state.focus == entity and state.desktop_revision == 2
    # Re-binding to a different app clears the previous target at once.
    sink.bind(Scope(AppIdentity(4242, 2), WIN, task_id="t1"))
    assert state.refs == [] and desktop_resolve(state, entity)["status"] == "gone"
    # Revoked: nothing readable, and a subscriber error cannot escape.
    sink.bind(Scope(APP, WIN, task_id="t1"))
    state.revoke()
    assert state.current() == {"status": "unavailable"}
    sink.on_table(object())  # malformed: logged and dropped


def _older_table():
    table = parse_table(dict(TABLE))
    table.frame_seq = 1
    return table


# ------------------------------------------------------------ 3. event delivery


def test_backend_events_reach_the_controller_once_and_survive_a_resume():
    async def run():
        client = ScriptedClient()
        from aivela.runtime.opencode.backend import OpenCodeBackend

        backend = OpenCodeBackend(client)
        runtime = TaskRuntime(act=Act())
        controller = TaskController(backend, runtime)
        bridge = BackendEventBridge(backend, controller, poll_s=0.01)
        bridge.start()
        try:
            results = []
            original = controller.on_event

            async def spy(task_id, event):
                out = await original(task_id, event)
                results.append((event.kind, out))
                return out

            controller.on_event = spy

            await controller.start("write records", task_id="t1")
            sid = backend._state("t1").session_id
            client.emit(sid, "session.next.step.started", {"step": "1"})
            # Two completions of the same turn arrive before the pump drains:
            # exactly one may take effect.
            client.emit(sid, "session.idle")
            client.emit(sid, "session.idle")
            assert await eventually(lambda: controller.states["t1"].status == "done")
            idles = [out for kind, out in results if kind == "session.idle"]
            assert idles.count({"done": True}) == 1
            assert {"ignored": True, "status": "done"} in idles

            # SSE disconnect without an idle: the backend ends unknown, resume
            # re-subscribes in the same session, and the bridge keeps following
            # without creating a second session or restarting a server.
            await controller.start("resume me", task_id="t2")
            s2 = backend._state("t2").session_id
            client.end_stream(s2)
            assert await eventually(lambda: backend._state("t2").completion.is_set())
            assert backend._state("t2").status == "unknown"
            resumed = await backend.resume("t2")
            assert resumed["resumed"] is True and resumed["status"] == "running"
            client.emit(s2, "session.idle")
            assert await eventually(lambda: controller.states["t2"].status == "done")
            assert len(client.sessions) == 2  # one per task, never per reconnect
            assert len([c for c in client.calls if c[0] == "create_session"]) == 2
        finally:
            await bridge.stop()
            await backend.close()

    asyncio.run(run())


# ---------------------------------------------------------------- 4. shutdown


def test_close_stops_local_input_then_sessions_log_and_children(tmp_path):
    async def run():
        order = []
        settings = Settings()

        class Backend:
            async def close(self):
                order.append("backend.close")

        class Client:
            async def aclose(self):
                order.append("client.aclose")

        class Server:
            proc = None

            async def stop(self):
                order.append("server.stop")

        class Journal:
            def flush(self):
                order.append("journal.flush")

        class Controller:
            states = {}

            async def shutdown(self):
                order.append("controller.interrupt")

        class Bridge:
            async def stop(self):
                order.append("bridge.stop")

        config = tmp_path / "opencode.json"
        config.write_text("{}", encoding="utf-8")
        rt = Runtime(settings)
        rt.local_input_stop = lambda task_id=None: order.append("local.input")
        rt.event_bridge = Bridge()
        rt.controller = Controller()
        rt.journal = Journal()
        rt.backend = Backend()
        rt.client = Client()
        rt.server = Server()
        rt.mcp_config = config
        await rt.close()
        assert order == [
            "local.input",
            "bridge.stop",
            "controller.interrupt",
            "journal.flush",
            "backend.close",
            "client.aclose",
            "server.stop",
        ]
        assert not config.exists()

        # Without a controller the backend sessions are still interrupted.
        order2 = []
        runtime_tasks = TaskRuntime(act=Act())
        runtime_tasks.register("t1", "ses_1")
        backend = SimpleNamespace(
            interrupt=AsyncRecorder(order2, "backend.interrupt"),
            close=AsyncRecorder(order2, "backend.close"),
        )

        class Client2:
            async def aclose(self):
                order2.append("client.aclose")

        rt2 = Runtime(settings)
        rt2.tasks = runtime_tasks
        rt2.backend = backend
        rt2.client = Client2()
        rt2.local_input_stop = lambda task_id=None: order2.append("local.input")
        await rt2.close()
        assert order2 == ["local.input", "backend.interrupt", "backend.close", "client.aclose"]

    asyncio.run(run())


class AsyncRecorder:
    def __init__(self, order, name):
        self.order = order
        self.name = name

    async def __call__(self, *args):
        self.order.append(self.name)
        return {}


# ------------------------------------------------------------------ 5. recovery


def _seed(journal, task_id, session_id, action_id, operation, status):
    journal.bind_session(task_id, "opencode", session_id, "running", 0)
    journal.record_prepared(action_id, task_id, 0, operation, "field")
    if status == "verified":
        journal.mark_executing(action_id)
        journal.mark_succeeded(action_id, {"result_count": 1})
        journal.mark_verified(action_id, {"written": 1})
    elif status == "succeeded":
        journal.mark_executing(action_id)
        journal.mark_succeeded(action_id, {"result_count": 1})
    elif status == "executing":
        journal.mark_executing(action_id)
    elif status == "prepared":
        pass
    else:
        raise AssertionError(status)


def test_startup_marks_unfinished_unknown_and_offers_options_without_running(tmp_path):
    async def run():
        journal, store = journal_for(tmp_path)
        # A verified action is finished and is not listed at startup; the
        # unfinished ones are what the user is asked about.
        _seed(journal, "t_done", "ses_1", "a1", "act:type", "verified")
        _seed(journal, "t_observe", "ses_2", "a2", "act:type", "executing")
        _seed(journal, "t_human", "ses_3", "a3", "act:send", "executing")
        _seed(journal, "t_execute", "ses_4", "a4", "act:type", "executing")
        # Native settings: no server, but the journal/recovery path still runs.
        rt = await bootstrap(Settings(), task_store=store, recovery_evidence={"t_execute": {"done": False}})
        try:
            assert sorted(rt.interrupted_actions) == ["a2", "a3", "a4"]
            decisions = {option["task_id"]: option["decision"] for option in rt.recovery_options}
            assert decisions == {
                "t_observe": "observe",
                "t_human": "needs_human",
                "t_execute": "execute",
            }
            for option in rt.recovery_options:
                assert option["auto"] is False
                assert set(option["options"]) == {"skip", "execute", "observe", "needs_human"}
                assert option["session"]["session_id"].startswith("ses_")
            # Offered, not executed: nothing resumed, nothing submitted.
            assert rt.backend is None and rt.controller is None
            assert all(option["action_id"] is not None for option in rt.recovery_options)
            pending = rt.status()["pending_verification"]
            assert {p["task_id"] for p in pending} == {"t_observe", "t_human"}
        finally:
            await rt.close()
        store.close()

    asyncio.run(run())


def test_build_recovery_plan_classifies_each_last_action(tmp_path):
    journal, store = journal_for(tmp_path)
    _seed(journal, "t1", "ses_1", "a1", "act:type", "executing")
    plan = build_recovery_plan(Recovery(journal, None))
    assert plan[0]["decision"] == "observe"
    # Evidence that it did not happen makes it executable again.
    plan = build_recovery_plan(Recovery(journal, None), {"t1": {"done": False}})
    assert plan[0]["decision"] == "execute"
    assert journal.action("a1")["status"] == "failed"
    store.close()


# --------------------------------------------------------------- 6. UI switches


def test_runtime_status_reports_switches_states_and_disabled_reasons():
    rt = Runtime(Settings())
    rt.note("journal disabled: no store")
    rt.journal = object()
    rt.recovery = object()
    rt.controller = SimpleNamespace(
        states={
            "t1": ControlState("t1", status=PAUSING),
            "t2": ControlState("t2", status=PAUSED),
            "t3": ControlState("t3", status=FAILED),
            "t4": ControlState("t4", status=RUNNING),
        }
    )
    rt.recovery_options = [
        {"task_id": "t9", "action_id": "a9", "decision": "observe", "reason": "read the target first"},
    ]
    rt.desktop_state = DesktopState()
    status = rt.status()
    assert status["backend"] == "native" and status["connected"] is False
    assert status["pausing"] == ["t1"] and status["paused"] == ["t2"]
    assert status["failed"] == ["t3"] and status["current_task"] == "t4"
    assert status["pending_verification"] == [
        {"task_id": "t9", "action_id": "a9", "decision": "observe", "reason": "read the target first"}
    ]
    assert status["features"]["planner_backend"] == {"value": "native", "enabled": True}
    assert status["features"]["desktop_state"]["enabled"] is True
    assert status["features"]["task_control"]["enabled"] is True
    assert "no store" in status["notes"][0]
    # An off switch carries its reason.
    rt.desktop_state = None
    rt.controller = None
    status = rt.status()
    assert status["features"]["desktop_state"]["reason"] == "desktop_state_enabled is false"
    assert status["features"]["task_control"]["reason"].startswith("off:")
