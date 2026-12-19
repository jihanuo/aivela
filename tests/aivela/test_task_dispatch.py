"""R2: every side-effecting OpenCode tool call goes through the one
TaskRuntime in the Aivela main process.

Offline, over a real loopback socket: a scripted TaskRuntime/journal/app
session stand in for the desktop, and an in-process MCP stdio client drives the
same tool closures OpenCode drives. Nothing here touches a real window, a real
model or a real OpenCode child; those are the BLOCKED items.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import socket
import time
from base64 import b64encode
from io import BytesIO

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image

from aivela.integration import mcp_server
from aivela.integration.bootstrap import Settings, bootstrap
from aivela.integration.mcp import (
    PermissionDenied,
    ToolPolicy,
    assert_restricted,
    build,
    opencode_mcp_config,
)
from aivela.integration.selflock import (
    ActionFailed,
    ActionRefused,
    ActiveWriteBindings,
    NoActiveTask,
    OriginBusy,
    ResultUnknown,
    StaleRevision,
    TaskRuntime,
    classify_action_result,
    session_act,
)
from aivela.integration.task_control import TaskControlClient, TaskControlServer
from aivela.runtime.opencode.backend import OpenCodeBackend
from aivela.tasks.controller import TaskController
from aivela.tasks.journal import TaskJournal
from freefall.tasks import TaskStore
from opencode_fakes import FakeClient

TOKEN = "a" * 40
CONTROL_TOKEN = "c" * 40
ORIGIN = "s_app"


# ------------------------------------------------------------------ fixtures


def _jpeg() -> str:
    buf = BytesIO()
    Image.new("RGB", (8, 6), "white").save(buf, "JPEG")
    return b64encode(buf.getvalue()).decode()


class FakeSession:
    """The authenticated app Session surface the entry serves."""

    def __init__(self, session_id: str = ORIGIN, act=None):
        self.id = session_id
        self.job = None
        self.calls: list[tuple[str, dict]] = []
        self._act = act

    async def call(self, op, **args):
        self.calls.append((op, args))
        if op == "observe":
            return {"jpeg": _jpeg(), "seq": 1, "label": "Listening", "mode": "dry-run", "tasks": []}
        if op == "act":
            if self._act is not None:
                return self._act(list(args["lines"]))
            return [f"{line} (ok)" for line in args["lines"]]
        if op == "stop":
            return {"stopped": True}
        raise ValueError(f"unexpected operation {op}")


class Recorder:
    """An act callable that records what actually reached the desktop."""

    def __init__(self, result=None):
        self.calls: list[list[str]] = []
        self._result = result

    async def __call__(self, lines):
        self.calls.append(list(lines))
        if self._result is not None:
            return self._result
        return [f"{line} (ok)" for line in lines]


def journal_for(tmp_path):
    store = TaskStore(tmp_path / "tasks.sqlite")
    journal = TaskJournal(store.db, path=tmp_path / "tasks.sqlite")
    journal.migrate()
    return journal, store


def runtime_for(tmp_path, act, *, authorize=None):
    journal, store = journal_for(tmp_path)
    runtime = TaskRuntime(act=act, journal=journal, authorize=authorize)
    return runtime, journal, store


async def start_server(runtime, session, *, bindings=None, origin=ORIGIN):
    server = TaskControlServer(runtime, session=session, bindings=bindings, expected_session=origin)
    await server.start()
    return server


def client_for(server, origin=ORIGIN):
    return TaskControlClient("127.0.0.1", server.port, server.token, origin)


def _env(**over):
    base = {
        "FREEFALL_MCP_STRICT": "1",
        "FREEFALL_MCP_TOKEN": TOKEN,
        "FREEFALL_PORT": "8766",
        "FREEFALL_MCP_EXPECTED_SESSION": ORIGIN,
        "AIVELA_TASK_CONTROL_PORT": "9",
        "AIVELA_TASK_CONTROL_TOKEN": CONTROL_TOKEN,
    }
    for key, value in over.items():
        if value is None:
            base.pop(key, None)
        else:
            base[key] = value
    return base


# ------------------------------------------------------- 1. one entry, one runtime


class ScriptedClient(FakeClient):
    """The fake server client plus the version check bootstrap performs."""

    def check_version(self, health):
        self.checked = health


def install_fake_opencode(monkeypatch):
    import importlib

    boot = importlib.import_module("aivela.integration.bootstrap")

    class FakeServer:
        def __init__(self, config):
            self.config = config
            self.base_url = "http://127.0.0.1:9"
            self.password = "pw"
            self.proc = None
            self.starts = 0

        async def start(self):
            self.starts += 1
            return None

        async def stop(self):
            pass

    client = ScriptedClient()
    monkeypatch.setattr(boot, "OpenCodeServer", FakeServer)
    monkeypatch.setattr(boot, "OpenCodeClient", lambda base_url, password: client)
    return boot, client


def test_bootstrap_exposes_one_entry_bound_to_the_assembled_runtime(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)

    async def run():
        exe = tmp_path / "opencode.exe"
        exe.write_bytes(b"MZ")
        boot, _client = install_fake_opencode(monkeypatch)
        store = TaskStore(tmp_path / "tasks.sqlite")
        session = FakeSession()
        recorder = Recorder()
        rt = await boot.bootstrap(
            Settings(planner_backend="opencode", task_control_enabled=True, opencode_bin=str(exe)),
            task_store=store,
            session=session,
            act=recorder,
            expected_session=ORIGIN,
            config_dir=tmp_path / "c",
            workdir=tmp_path / "w",
            data_dir=tmp_path / "d",
            mcp_port=8766,
            mcp_token=TOKEN,
        )
        try:
            # Exactly one task table, and the entry serves that instance.
            assert rt.task_control is not None
            assert rt.task_control.runtime is rt.tasks
            assert rt.controller is not None and rt.controller.runtime is rt.tasks
            assert rt.controller.bindings is rt.active_bindings
            assert rt.controller.origin == ORIGIN
            assert rt.status()["task_control"]["dispatch_entry"] is True
            info = rt.task_control.info()
            assert info.port != 8766 and 1 <= info.port <= 65535
            assert len(info.token) >= 32 and info.token.isascii()
            cfg = json.loads((tmp_path / "c" / "opencode-config" / "opencode.json").read_text(encoding="utf-8"))
            env = cfg["mcp"]["aivela-desktop"]["environment"]
            assert env["AIVELA_TASK_CONTROL_PORT"] == str(info.port)
            assert env["AIVELA_TASK_CONTROL_TOKEN"] == info.token
            assert_restricted(cfg)  # the extra variables do not reopen anything
            # The per-run token never reaches the diagnostics.
            assert info.token not in caplog.text
            # Delegation binds the Brain session to the task it created.
            started = await rt.controller.start("write one record", task_id="t1")
            assert started["task_id"] == "t1"
            assert rt.active_bindings.active(ORIGIN) == ("t1", 0)
            client = client_for(rt.task_control)
            out = await client.act(['click @"Name field"'])
            assert out == ['click @"Name field" (ok)']  # the tool's list contract is unchanged
            row = rt.journal.actions("t1")[-1]
            assert row["task_id"] == "t1" and row["operation"] == "act:mcp" and row["status"] == "succeeded"
            # The explicit act path (what the app injects around its Session) got it.
            assert recorder.calls == [["click @\"Name field\""]]
        finally:
            await rt.close()
        assert rt.task_control is None or rt.task_control.port is None
        assert not (tmp_path / "c" / "opencode-config" / "opencode.json").exists()
        store.close()

    asyncio.run(run())


def test_a_second_concurrent_task_for_one_brain_session_is_refused_before_submit(tmp_path):
    async def run():
        from opencode_fakes import FakeClient

        journal, store = journal_for(tmp_path)
        backend = OpenCodeBackend(FakeClient())
        runtime = TaskRuntime(act=Recorder(), journal=journal)
        bindings = ActiveWriteBindings()
        controller = TaskController(backend, runtime, journal, bindings=bindings, origin=ORIGIN)
        try:
            await controller.start("first task", task_id="t1")
            assert bindings.active(ORIGIN) == ("t1", 0)
            with pytest.raises(OriginBusy):
                await controller.start("second task", task_id="t2")
            # Refused before submit: no second session was created.
            assert list(backend.task_ids()) == ["t1"]
            assert bindings.active(ORIGIN) == ("t1", 0)
        finally:
            await backend.close()
            store.close()

    asyncio.run(run())


# ------------------------------------- 2. the MCP tool closure uses the entry


def test_restricted_act_runs_validate_then_run_action_then_session(tmp_path, monkeypatch):
    async def run():
        journal, store = journal_for(tmp_path)
        session = FakeSession()
        # The real act path: Session.call('act') through session_act.
        runtime = TaskRuntime(act=session_act(session), journal=journal)
        runtime.register("t1", "ses_1", revision=0)
        bindings = ActiveWriteBindings()
        bindings.bind(ORIGIN, "t1", 0)
        server = await start_server(runtime, session, bindings=bindings)
        try:
            endpoint = tmp_path / "control-8766.json"
            endpoint.write_text(json.dumps({"port": 8766, "token": TOKEN}), encoding="utf-8")
            monkeypatch.setattr(mcp_server, "socket_path", lambda port: endpoint)
            env = _env(AIVELA_TASK_CONTROL_PORT=str(server.port), AIVELA_TASK_CONTROL_TOKEN=server.token)
            bridge = mcp_server.bridge_from_env(env)
            assert bridge.dispatch is not None

            order: list[str] = []
            original_validate = ToolPolicy.validate

            def validate(self, name, args):
                order.append("validate")
                return original_validate(self, name, args)

            monkeypatch.setattr(ToolPolicy, "validate", validate)
            original_prepared = journal.record_prepared
            original_executing = journal.mark_executing

            def prepared(*args, **kwargs):
                order.append("prepared")
                return original_prepared(*args, **kwargs)

            def executing(*args, **kwargs):
                order.append("executing")
                return original_executing(*args, **kwargs)

            journal.record_prepared = prepared  # type: ignore[method-assign]
            journal.mark_executing = executing  # type: ignore[method-assign]
            original_session_call = session.call

            async def traced_call(op, **args):
                if op == "act":
                    order.append("act")
                return await original_session_call(op, **args)

            session.call = traced_call  # type: ignore[method-assign]
            bridge.inner.call = _CountingCall(order)

            async with create_connected_server_and_client_session(build(bridge)) as mcp:
                listed = await mcp.list_tools()
                acted = await mcp.call_tool("freefall_act", {"lines": ["press enter"]})
                observed = await mcp.call_tool("freefall_observe", {})
                stopped = await mcp.call_tool("freefall_stop", {})
            assert sorted(tool.name for tool in listed.tools) == ["freefall_act", "freefall_observe", "freefall_stop"]
            assert not acted.isError and not observed.isError and not stopped.isError
            # validate -> run_action (prepared, executing) -> Session.call('act').
            assert order[:4] == ["validate", "prepared", "executing", "act"]
            assert order.count("act") == 1
            bridge.inner.call.assert_not_awaited()
            assert session.calls[0] == ("act", {"lines": ["press enter"]})
            assert session.job is None  # the OpenCode listener never parks Session.job
            assert [op for op, _ in session.calls] == ["act", "observe", "stop"]
            assert server.ops == ["run_action", "observe", "stop"]
            rows = journal.actions("t1")
            assert [row["status"] for row in rows] == ["succeeded"]
            assert rows[0]["operation"] == "act:mcp"
        finally:
            await server.stop()
            store.close()

    asyncio.run(run())


class _CountingCall:
    def __init__(self, order):
        self.order = order
        self.await_count = 0

    async def __call__(self, op, **args):
        self.await_count += 1
        self.order.append("bridge:" + op)
        return {}

    def assert_not_awaited(self):
        assert self.await_count == 0


def test_point_also_goes_through_run_action(tmp_path):
    async def run():
        recorder = Recorder()
        runtime, journal, store = runtime_for(tmp_path, recorder)
        runtime.register("t1", "ses_1", revision=0)
        bindings = ActiveWriteBindings()
        bindings.bind(ORIGIN, "t1", 0)
        server = await start_server(runtime, FakeSession(), bindings=bindings)
        try:
            client = client_for(server)
            bridge = _bridge_with_dispatch(client, allow_point=True)
            async with create_connected_server_and_client_session(build(bridge)) as mcp:
                listed = await mcp.list_tools()
                pointed = await mcp.call_tool("freefall_point", {"instruction": 'Click "Apply"'})
            assert "freefall_point" in {tool.name for tool in listed.tools}
            assert not pointed.isError
            assert recorder.calls == [['point "Click \\"Apply\\""']]
            assert journal.actions("t1")[0]["operation"] == "act:mcp"
        finally:
            await server.stop()
            store.close()

    asyncio.run(run())


def _bridge_with_dispatch(client, *, allow_point=False):
    from aivela.integration.mcp import RestrictedBridge

    return RestrictedBridge(
        ToolPolicy(allow_point=allow_point),
        dispatch=client,
        expected_session=ORIGIN,
    )


# ------------------------------------------------ 3. binding: refuse or bind


def test_no_active_task_or_wrong_origin_is_refused_without_side_effects(tmp_path):
    async def run():
        recorder = Recorder()
        runtime, journal, store = runtime_for(tmp_path, recorder)
        runtime.register("t1", "ses_1", revision=0)
        bindings = ActiveWriteBindings()
        server = await start_server(runtime, FakeSession(), bindings=bindings)
        try:
            # No task bound yet: nothing is attached to the newest task.
            with pytest.raises(NoActiveTask):
                await client_for(server).act(["press enter"])
            assert recorder.calls == [] and journal.actions() == []
            # Bound, but the call names another Brain session.
            bindings.bind(ORIGIN, "t1", 0)
            with pytest.raises(PermissionDenied):
                await client_for(server, origin="s_other").act(["press enter"])
            assert recorder.calls == [] and journal.actions() == []
        finally:
            await server.stop()
            store.close()

    asyncio.run(run())


def test_model_supplied_task_and_revision_are_not_an_authorization(tmp_path):
    async def run():
        recorder = Recorder()
        runtime, journal, store = runtime_for(tmp_path, recorder)
        runtime.register("t1", "ses_1", revision=0)
        runtime.register("t2", "ses_2", revision=5)
        bindings = ActiveWriteBindings()
        bindings.bind(ORIGIN, "t1", 0)
        server = await start_server(runtime, FakeSession(), bindings=bindings)
        try:
            client = client_for(server)
            out = await client._call("run_action", lines=["press enter"], task_id="t2", revision=5)
            assert out == ["press enter (ok)"]
            row = journal.actions("t1")[-1]
            # The trusted binding named t1; the model's t2/revision were ignored.
            assert row["task_id"] == "t1" and row["revision"] == 0
        finally:
            await server.stop()
            store.close()

    asyncio.run(run())


def test_an_advance_the_binding_did_not_see_is_refused_as_stale(tmp_path):
    async def run():
        recorder = Recorder()
        runtime, journal, store = runtime_for(tmp_path, recorder)
        runtime.register("t1", "ses_1", revision=0)
        bindings = ActiveWriteBindings()
        bindings.bind(ORIGIN, "t1", 0)
        server = await start_server(runtime, FakeSession(), bindings=bindings)
        try:
            # An untrusted advance: the runtime moved, the binding did not.
            runtime.update("t1", 1)
            with pytest.raises(StaleRevision):
                await client_for(server).act(["press enter"])
            assert recorder.calls == [] and journal.actions() == []
            # The trusted modification rebinds the new revision and runs.
            bindings.bind(ORIGIN, "t1", 1)
            out = await client_for(server).act(["press enter"])
            assert out == ["press enter (ok)"]
            assert journal.actions("t1")[-1]["revision"] == 1
        finally:
            await server.stop()
            store.close()

    asyncio.run(run())


# --------------------------------------------------- 4. pause and cancellation


def test_pause_freezes_a_write_that_is_still_waiting_for_the_desktop(tmp_path):
    """The recheck happens under the global writer lock, not only at entry."""

    async def run():
        gate = asyncio.Event()
        entered = asyncio.Event()

        class GatedAct:
            def __init__(self):
                self.calls: list[list[str]] = []

            async def __call__(self, lines):
                self.calls.append(list(lines))
                entered.set()
                await gate.wait()
                return [f"{line} (ok)" for line in lines]

        act = GatedAct()
        runtime, journal, store = runtime_for(tmp_path, act)
        runtime.register("tA", "ses_A", revision=0)
        runtime.register("tB", "ses_B", revision=0)
        try:
            a = asyncio.create_task(runtime.run_action("tA", 0, "act:mcp", ["a"], action_id="a1"))
            await entered.wait()
            b = asyncio.create_task(runtime.run_action("tB", 0, "act:mcp", ["b"], action_id="a2"))
            await asyncio.sleep(0.03)  # B is waiting for the writer
            runtime.update("tB", 0, status="paused")  # what controller.pause records
            gate.set()
            assert (await a)["ok"]
            with pytest.raises(ActionRefused):
                await b
            assert act.calls == [["a"]]  # B never reached the desktop
            assert journal.actions("tA") and journal.actions("tB") == []
        finally:
            gate.set()
            store.close()

    asyncio.run(run())


def test_a_paused_task_refuses_a_new_mcp_dispatch(tmp_path):
    async def run():
        recorder = Recorder()
        runtime, journal, store = runtime_for(tmp_path, recorder)
        runtime.register("t1", "ses_1", revision=0)
        bindings = ActiveWriteBindings()
        bindings.bind(ORIGIN, "t1", 0)
        server = await start_server(runtime, FakeSession(), bindings=bindings)
        try:
            runtime.update("t1", 0, status="paused")
            with pytest.raises(ActionRefused):
                await client_for(server).act(["press enter"])
            assert recorder.calls == [] and journal.actions() == []
        finally:
            await server.stop()
            store.close()

    asyncio.run(run())


def test_two_mcp_connections_for_the_same_window_wait_their_turn(tmp_path):
    """Two MCP sessions, one window: writes serialize; the second waits."""

    async def run():
        class TimedAct:
            def __init__(self):
                self.intervals: list[tuple[float, float]] = []
                self.inside = 0
                self.max_inside = 0

            async def __call__(self, lines):
                start = time.monotonic()
                self.inside += 1
                self.max_inside = max(self.max_inside, self.inside)
                try:
                    await asyncio.sleep(0.06)
                finally:
                    self.inside -= 1
                    self.intervals.append((start, time.monotonic()))
                return [f"{line} (ok)" for line in lines]

        act = TimedAct()
        runtime, journal, store = runtime_for(tmp_path, act)
        runtime.register("t1", "ses_1", revision=0)
        bindings = ActiveWriteBindings()
        bindings.bind(ORIGIN, "t1", 0)
        server = await start_server(runtime, FakeSession(), bindings=bindings)
        try:
            results = await asyncio.gather(
                client_for(server).act(["click A"]),
                client_for(server).act(["type B"]),
                client_for(server).act(["click C"]),
            )
            assert all(isinstance(result, list) for result in results), [type(result).__name__ for result in results]
            assert act.max_inside == 1
            ordered = sorted(act.intervals)
            for previous, current in zip(ordered, ordered[1:]):
                assert current[0] >= previous[1]  # the write intervals never overlap
            assert len(journal.actions()) == 3
        finally:
            await server.stop()
            store.close()

    asyncio.run(run())


# --------------------------------------------------- 5. results and late events


def test_each_line_is_judged_on_what_it_did(tmp_path):
    async def run():
        runtime, journal, store = runtime_for(tmp_path, Recorder(["type \"x\" (denied: risk 1.00)"]))
        runtime.register("t1", "ses_1", revision=0)
        try:
            with pytest.raises(ActionFailed):
                await runtime.run_action("t1", 0, "act:mcp", ['type "x"'], action_id="a1")
            assert journal.action("a1")["status"] == "failed"
            assert journal.actions(status="succeeded") == []
        finally:
            store.close()

    asyncio.run(run())


def test_an_interrupted_batch_is_unknown_not_success(tmp_path):
    async def run():
        runtime, journal, store = runtime_for(tmp_path, Recorder(["type \"x\" (skipped: interrupted)"]))
        runtime.register("t1", "ses_1", revision=0)
        try:
            with pytest.raises(ResultUnknown):
                await runtime.run_action("t1", 0, "act:mcp", ['type "x"'], action_id="a1")
            assert journal.action("a1")["status"] == "unknown"
            assert journal.actions(status="succeeded") == []
        finally:
            store.close()

    asyncio.run(run())


def test_a_short_batch_cannot_be_recorded_as_success(tmp_path):
    async def run():
        runtime, journal, store = runtime_for(tmp_path, Recorder(["click \"a\" (ok)"]))
        runtime.register("t1", "ses_1", revision=0)
        try:
            with pytest.raises(ResultUnknown):
                await runtime.run_action("t1", 0, "act:mcp", ['click "a"', 'click "b"'], action_id="a1")
            assert journal.action("a1")["status"] == "unknown"
        finally:
            store.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("result", "expected_lines", "status"),
    [
        (["click \"a\" (ok)", "type \"b\" (ok, simulated)"], 2, "succeeded"),
        (["click \"a\" (error: no pointer lane)"], 1, "failed"),
        (["click \"a\" (refused: private mode)"], 1, "failed"),
        (["click \"a\" (skipped: an earlier line was refused)"], 1, "unknown"),
        (["click \"a\" (not drawn: off screen)"], 1, "unknown"),
        (["click \"a\""], 1, "unknown"),
        ([], 1, "unknown"),
        ({"ok": True}, 1, "succeeded"),  # legacy non-line act callbacks keep their contract
    ],
)
def test_classify_action_result(result, expected_lines, status):
    assert classify_action_result(result, expected_lines)[0] == status


def test_late_events_do_not_revive_a_task_or_its_binding(tmp_path):
    async def run():
        from opencode_fakes import FakeClient
        from aivela.runtime.opencode.events import NormalizedEvent

        journal, store = journal_for(tmp_path)
        backend = OpenCodeBackend(FakeClient())
        runtime = TaskRuntime(act=Recorder(), journal=journal)
        bindings = ActiveWriteBindings()
        controller = TaskController(backend, runtime, journal, bindings=bindings, origin=ORIGIN)
        session = FakeSession()
        server = await start_server(runtime, session, bindings=bindings)
        try:
            started = await controller.start("write records", task_id="t1")
            assert bindings.active(ORIGIN) == ("t1", 0)
            cancelled = await controller.cancel(started["task_id"])
            assert cancelled["status"] == "cancelled"
            assert bindings.active(ORIGIN) is None
            # A late completion cannot revive it.
            late = await controller.on_event("t1", NormalizedEvent("session.idle", "ses", "evt", 9, 1.0, {}))
            assert late == {"ignored": True, "status": "cancelled"}
            # And a late write finds no active task to attach to.
            with pytest.raises(NoActiveTask):
                await client_for(server).act(["press enter"])
        finally:
            await server.stop()
            await backend.close()
            store.close()

    asyncio.run(run())


def test_completion_releases_the_binding_so_the_next_task_is_not_labelled(tmp_path):
    async def run():
        from opencode_fakes import FakeClient
        from aivela.runtime.opencode.events import NormalizedEvent

        journal, store = journal_for(tmp_path)
        backend = OpenCodeBackend(FakeClient())
        runtime = TaskRuntime(act=Recorder(), journal=journal)
        bindings = ActiveWriteBindings()
        controller = TaskController(backend, runtime, journal, bindings=bindings, origin=ORIGIN)
        server = await start_server(runtime, FakeSession(), bindings=bindings)
        try:
            first = await controller.start("first", task_id="t1")
            sid = backend._state("t1").session_id
            await controller.on_event("t1", NormalizedEvent("session.idle", sid, "evt", 1, 1.0, {}))
            assert controller.states["t1"].status == "done"
            assert bindings.active(ORIGIN) is None
            # The origin is free for a genuinely new task, which gets its own id.
            second = await controller.start("second", task_id="t2")
            assert bindings.active(ORIGIN) == ("t2", 0)
            assert second["task_id"] == "t2"
        finally:
            await server.stop()
            await backend.close()
            store.close()

    asyncio.run(run())


# --------------------------------------------- 6. observe/stop keep their meaning


def test_observe_and_stop_keep_the_authorized_session_semantics(tmp_path):
    async def run():
        recorder = Recorder()
        runtime, journal, store = runtime_for(tmp_path, recorder)
        runtime.register("t1", "ses_1", revision=0)
        bindings = ActiveWriteBindings()
        bindings.bind(ORIGIN, "t1", 0)
        session = FakeSession()
        server = await start_server(runtime, session, bindings=bindings)
        try:
            client = client_for(server)
            seen = await client.observe()
            assert seen["seq"] == 1 and seen["jpeg"]
            assert await client.stop() == {"stopped": True}
            assert [op for op, _ in session.calls] == ["observe", "stop"]
            # Neither op dispatched a task action.
            assert recorder.calls == [] and journal.actions() == []
            assert server.ops == ["observe", "stop"]
            # Another Brain session is refused, as the strict Bridge would.
            with pytest.raises(PermissionDenied):
                await client_for(server, origin="s_other").observe()
        finally:
            await server.stop()
            store.close()

    asyncio.run(run())


# ------------------------------------------------------- 7. child-side guarantees


def test_the_child_path_builds_no_task_table_or_lock_of_its_own():
    entry_source = inspect.getsource(mcp_server)
    client_source = inspect.getsource(TaskControlClient)
    for source in (entry_source, client_source):
        assert "TaskRuntime(" not in source
        assert "ActiveWriteBindings(" not in source
        assert "asyncio.Lock()" not in source
        assert "record_prepared" not in source  # no local action journal


@pytest.mark.parametrize(
    "over",
    [
        {"AIVELA_TASK_CONTROL_PORT": None},
        {"AIVELA_TASK_CONTROL_TOKEN": None},
        {"AIVELA_TASK_CONTROL_PORT": "0"},
        {"AIVELA_TASK_CONTROL_TOKEN": "short"},
        {"FREEFALL_MCP_EXPECTED_SESSION": None},
    ],
)
def test_a_half_configured_dispatch_entry_is_refused(over):
    with pytest.raises(ValueError):
        mcp_server.dispatch_from_env(_env(**over))


def test_a_control_entry_that_is_down_refuses_to_serve(tmp_path, monkeypatch):
    endpoint = tmp_path / "control-8766.json"
    endpoint.write_text(json.dumps({"port": 8766, "token": TOKEN}), encoding="utf-8")
    monkeypatch.setattr(mcp_server, "socket_path", lambda port: endpoint)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    for key, value in _env(
        AIVELA_TASK_CONTROL_PORT=str(closed_port),
        AIVELA_TASK_CONTROL_TOKEN=CONTROL_TOKEN,
    ).items():
        monkeypatch.setenv(key, value)
    # No fallback to Bridge.act: the child exits non-zero instead.
    assert mcp_server.main() == 2


def test_the_config_validator_rejects_a_half_control_environment():
    good = opencode_mcp_config(8766, TOKEN, task_control=(9999, CONTROL_TOKEN))
    assert_restricted(good)
    broken = json.loads(json.dumps(good))
    del broken["mcp"]["aivela-desktop"]["environment"]["AIVELA_TASK_CONTROL_TOKEN"]
    with pytest.raises(PermissionDenied):
        assert_restricted(broken)
    bad_port = json.loads(json.dumps(good))
    bad_port["mcp"]["aivela-desktop"]["environment"]["AIVELA_TASK_CONTROL_PORT"] = "0"
    with pytest.raises(PermissionDenied):
        assert_restricted(bad_port)
    with pytest.raises(ValueError):
        opencode_mcp_config(8766, TOKEN, task_control=(9999, "short"))
