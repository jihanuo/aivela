"""R1 production hook: owner-only startup, real wiring, one runtime, clean
teardown, failure cleanup and the brain's hook environment. No real OpenCode
process, network or API key is used."""

import asyncio
import importlib
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import freefall.server
from aivela.desktop_state import Scope
from aivela.integration import production
from aivela.integration.bootstrap import Settings, prepare_opencode_config
from freefall.elements import ElementStore
from opencode_fakes import FakeClient

TOKEN = "brain-token-" + "b" * 32
SECRET = "sk-testsecret0123456789abcdef"
WS_PORT = 8765


class FakeSession:
    """The authenticated app Session surface the hook and bootstrap use."""

    def __init__(self, sid="s_owner", *, owner=True, target_app="Notepad", fail_emit=False):
        self.owner = owner
        self.id = sid
        self.target_app = target_app
        self.elements = ElementStore()
        self.calls = []
        self.events = []
        self.fail_emit = fail_emit
        self.closed = False

    async def call(self, op, **kw):
        self.calls.append((op, kw))
        if op == "act":
            return [f"{line} (ok)" for line in kw.get("lines", [])]
        if op == "stop":
            return {"stopped": True}
        return None

    async def emit(self, kind, **data):
        if self.fail_emit:
            raise ConnectionError("websocket closed")
        self.events.append((kind, data))

    def kinds(self):
        return [kind for kind, _ in self.events]

    def of(self, kind):
        return [data for k, data in self.events if k == kind]


def configure_env(
    monkeypatch,
    tmp_path,
    *,
    backend="opencode",
    desktop="1",
    task_control="1",
    token=TOKEN,
    endpoint_path=None,
    provider_spec="deepseek:deepseek-flash",
    data_dir=None,
):
    exe = tmp_path / "opencode.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setenv("FREEFALL_PLANNER_BACKEND", backend)
    monkeypatch.setenv("FREEFALL_OPENCODE_BIN", str(exe))
    monkeypatch.setenv("FREEFALL_DESKTOP_STATE", desktop)
    monkeypatch.setenv("FREEFALL_TASK_CONTROL", task_control)
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(data_dir or (tmp_path / "data")))
    monkeypatch.setenv("FREEFALL_RUNTIME_HOOK", "aivela.integration.production:hook")
    # Production startup requires the provider credential; these tests never
    # call the network, so a dummy value satisfies the MissingKey gate.
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-dummy-hook-000000000000")
    if endpoint_path is None:
        endpoint = tmp_path / f"control-{WS_PORT}.json"
        endpoint.write_text(json.dumps({"port": 54321, "token": token}), encoding="utf-8")
    else:
        endpoint = Path(endpoint_path)
    monkeypatch.setattr(freefall.server, "socket_path", lambda port: endpoint)
    cfg = SimpleNamespace(provider=provider_spec, data_dir=str(data_dir or (tmp_path / "data")))
    return cfg, endpoint


class FakeServer:
    def __init__(self, config):
        self.config = config
        self.base_url = "http://127.0.0.1:9"
        self.password = "pw-" + "x" * 40
        self.proc = None
        self.starts = 0
        self.stops = 0


def install_fake_opencode(monkeypatch, *, fail_version=False):
    boot = importlib.import_module("aivela.integration.bootstrap")
    servers = []
    clients = []

    class Server(FakeServer):
        def __init__(self, config):
            super().__init__(config)
            servers.append(self)

        async def start(self):
            self.starts += 1
            return None

        async def stop(self):
            self.stops += 1

    class Client(FakeClient):
        def __init__(self, base_url, password):
            super().__init__()
            self.base_url = base_url
            self.password = password
            self.checked = None
            self.closed_count = 0
            clients.append(self)

        def check_version(self, health):
            if fail_version:
                raise RuntimeError("OpenCode version check failed")
            self.checked = health

        async def aclose(self):
            self.closed_count += 1

    monkeypatch.setattr(boot, "OpenCodeServer", Server)
    monkeypatch.setattr(boot, "OpenCodeClient", lambda base_url, password: Client(base_url, password))
    return boot, servers, clients


def wrap_bootstrap(monkeypatch):
    real = production.bootstrap
    calls = []

    async def recording(settings, **kwargs):
        calls.append((settings, kwargs))
        return await real(settings, **kwargs)

    monkeypatch.setattr(production, "bootstrap", recording)
    return calls


def closed(connection):
    try:
        connection.db.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


def test_non_owner_session_never_starts_the_runtime(monkeypatch, tmp_path):
    async def run():
        cfg, _ = configure_env(monkeypatch, tmp_path)
        calls = []

        async def spy(settings, **kwargs):
            calls.append((settings, kwargs))
            raise AssertionError("bootstrap must not run for a non-owner")

        monkeypatch.setattr(production, "bootstrap", spy)
        hook = production.hook(cfg, host="127.0.0.1", port=WS_PORT)
        session = FakeSession(owner=False)
        await hook.session_ready(session, host="127.0.0.1", port=WS_PORT)
        await hook.session_closed(session)
        assert calls == []
        assert session.events == []
        assert hook.runtime is None and hook.generation == 0

    asyncio.run(run())


def test_owner_ready_wires_real_runtime_and_emits_ready_then_closed(monkeypatch, tmp_path):
    async def run():
        cfg, _ = configure_env(monkeypatch, tmp_path)
        monkeypatch.setenv("DEEPSEEK_API_KEY", SECRET)
        boot, servers, clients = install_fake_opencode(monkeypatch)
        calls = wrap_bootstrap(monkeypatch)
        hook = production.hook(cfg, host="127.0.0.1", port=WS_PORT)
        assert hook is not None and hook.generation == 0
        session = FakeSession(target_app="Notepad")

        await hook.session_ready(session, host="127.0.0.1", port=WS_PORT)

        assert len(calls) == 1
        settings, kwargs = calls[0]
        assert settings.planner_backend == "opencode"
        assert settings.desktop_state_enabled is True and settings.task_control_enabled is True
        assert settings.opencode_bin == str(tmp_path / "opencode.exe")
        assert settings.provider == "deepseek" and settings.model == "deepseek-flash"
        assert kwargs["session"] is session
        assert kwargs["expected_session"] == session.id
        assert kwargs["mcp_port"] == WS_PORT
        assert kwargs["mcp_token"] == TOKEN
        assert kwargs["mcp_python"] == sys.executable
        assert kwargs.get("table_subscriber") is None
        assert kwargs["live_backend"] is None
        assert Path(kwargs["workdir"]).is_relative_to(tmp_path / "data" / "runtime")
        assert Path(kwargs["data_dir"]).is_relative_to(tmp_path / "data" / "runtime")
        assert Path(kwargs["config_dir"]).is_relative_to(tmp_path / "data" / "runtime")
        store = kwargs["task_store"]
        assert store.session == session.id
        assert store.db.execute("SELECT version FROM aivela_schema").fetchone() == (1,)
        assert (tmp_path / "data" / "tasks.sqlite").is_file()

        scope = kwargs["scope"]
        assert isinstance(scope, Scope)
        assert scope.task_id is None and scope.window.instance.startswith("target_app:")
        runtime = hook.runtime
        assert runtime is not None and hook.active_session_id == session.id
        assert runtime.desktop_state is not None and runtime.desktop_state.authorized
        assert session.elements.subscriber is runtime.table_subscriber

        # The real session_act path is wired to the Session's own call.
        act = kwargs["act"]
        result = await act(["click #1"])
        assert result == ["click #1 (ok)"]
        assert session.calls[-1] == ("act", {"lines": ["click #1"]})

        # local_stop goes through Session.call("stop").
        await kwargs["local_stop"](None)
        assert session.calls[-1] == ("stop", {})

        # authorize checks the real controller state, revision and owner.
        authorize = kwargs["authorize"]
        assert runtime.controller is not None and runtime.tasks is not None
        snap = await runtime.controller.start("write a note")
        task_id = snap["task_id"]
        assert authorize(task_id, snap["revision"]) is True
        assert authorize(task_id, snap["revision"] + 1) is False
        assert authorize("unknown-task", 0) is False
        # A task revision bump moves both controller and runtime revision.
        runtime.tasks.update(task_id, 1)
        runtime.controller.states[task_id].revision = 1
        assert authorize(task_id, 0) is False
        assert authorize(task_id, 1) is True

        # runtime.ready was emitted once to the owner with control endpoint.
        ready = session.of("runtime.ready")
        assert len(ready) == 1
        data = ready[0]
        control_token = runtime.task_control.token
        assert data["generation"] == 1
        assert data["backend"] == "opencode"
        assert data["control"] == {
            "host": "127.0.0.1",
            "port": runtime.task_control.port,
            "token": control_token,
            "origin": session.id,
        }
        assert set(data["capabilities"]) == set(production.CAPABILITY_KEYS)
        assert all(isinstance(v, bool) for v in data["capabilities"].values())
        assert all(data["capabilities"].values())
        # The task-control token/endpoint never enters notes/status or the
        # non-ready events; the brain's MCP token is never emitted either.
        assert control_token and len(control_token) >= 32 and control_token != TOKEN
        blob = json.dumps(runtime.status(), default=str) + " ".join(runtime.notes)
        assert control_token not in blob and TOKEN not in blob
        assert TOKEN not in json.dumps(session.events, default=str)
        assert control_token not in json.dumps(session.of("runtime.stopped"), default=str)

        # Disconnect closes the runtime in Runtime.close's order and emits stopped.
        await hook.session_closed(session)
        assert hook.runtime is None and hook.active_session_id is None
        assert servers[0].starts == 1 and servers[0].stops == 1
        assert clients[0].closed_count == 1
        assert session.calls[-1] == ("stop", {})
        assert runtime.desktop_state.authorized is False
        stopped = session.of("runtime.stopped")
        assert stopped and stopped[-1]["generation"] == 1
        assert stopped[-1]["reason"] and len(stopped[-1]["reason"]) <= 200
        assert authorize(task_id, 1) is False
        assert closed(store)
        # The token-bearing config is removed with the child.
        assert not (Path(kwargs["config_dir"]) / "opencode-config" / "opencode.json").exists()

    asyncio.run(run())


def test_duplicate_ready_closes_old_runtime_and_generation_increases(monkeypatch, tmp_path):
    async def run():
        cfg, _ = configure_env(monkeypatch, tmp_path)
        boot, servers, clients = install_fake_opencode(monkeypatch)
        calls = wrap_bootstrap(monkeypatch)
        hook = production.hook(cfg, host="127.0.0.1", port=WS_PORT)
        first = FakeSession("s_one", target_app="Notepad")

        await hook.session_ready(first, host="127.0.0.1", port=WS_PORT)
        runtime1 = hook.runtime
        ready1 = first.of("runtime.ready")[0]
        old_authorize = calls[0][1]["authorize"]
        old_store = calls[0][1]["task_store"]
        assert runtime1 is not None and hook.generation == 1
        assert len(servers) == 1 and servers[0].starts == 1 and servers[0].stops == 0

        second = FakeSession("s_two", target_app="Notepad")
        await hook.session_ready(second, host="127.0.0.1", port=WS_PORT)

        assert hook.generation == 2
        runtime2 = hook.runtime
        assert runtime2 is not None and runtime2 is not runtime1
        assert hook.active_session_id == "s_two"
        # Old runtime closed before the new one started; exactly one active.
        assert servers[0].stops == 1 and clients[0].closed_count == 1
        assert len(servers) == 2 and servers[1].starts == 1 and servers[1].stops == 0
        assert sum(1 for s in servers if s.starts == 1 and s.stops == 0) == 1
        assert first.calls[-1] == ("stop", {})
        assert closed(old_store)
        stopped = first.of("runtime.stopped")
        assert stopped and stopped[-1]["generation"] == 1
        assert old_authorize("anything", 0) is False

        ready2 = second.of("runtime.ready")
        assert len(ready2) == 1 and ready2[0]["generation"] == 2
        assert ready2[0]["control"]["origin"] == "s_two"
        # Old grants/tokens are not reused.
        assert ready2[0]["control"]["token"] != ready1["control"]["token"]
        assert runtime2.task_control.token == ready2[0]["control"]["token"]
        assert runtime1.task_control.token == ready1["control"]["token"]

        # A stale close from the older session is ignored.
        events_before = len(second.events)
        await hook.session_closed(first)
        assert hook.runtime is runtime2
        assert servers[1].stops == 0
        assert len(second.events) == events_before

        await hook.session_closed(second)
        assert hook.runtime is None
        assert servers[1].stops == 1 and clients[1].closed_count == 1
        stopped2 = second.of("runtime.stopped")
        assert stopped2 and stopped2[-1]["generation"] == 2

    asyncio.run(run())


def test_bootstrap_failure_emits_sanitized_stopped_and_releases_store(monkeypatch, tmp_path):
    async def run():
        cfg, _ = configure_env(monkeypatch, tmp_path)
        monkeypatch.setenv("DEEPSEEK_API_KEY", SECRET)
        calls = []

        async def failing(settings, **kwargs):
            calls.append((settings, kwargs))
            raise RuntimeError(f"startup failed key={SECRET} token={TOKEN} Authorization: Bearer abcdefghijkl")

        monkeypatch.setattr(production, "bootstrap", failing)
        hook = production.hook(cfg, host="127.0.0.1", port=WS_PORT)
        session = FakeSession(target_app="Notepad")

        await hook.session_ready(session, host="127.0.0.1", port=WS_PORT)

        assert len(calls) == 1
        store = calls[0][1]["task_store"]
        assert closed(store)
        assert hook.runtime is None and hook.active_session_id is None
        assert session.of("runtime.ready") == []
        stopped = session.of("runtime.stopped")
        assert len(stopped) == 1
        assert stopped[0]["generation"] == 1
        reason = stopped[0]["reason"]
        assert reason and len(reason) <= 200 and "\n" not in reason
        assert SECRET not in reason and TOKEN not in reason and "abcdefghijkl" not in reason
        assert "failed" in reason

    asyncio.run(run())


def test_bootstrap_partial_failure_stops_server_and_task_control(monkeypatch, tmp_path):
    async def run():
        cfg, _ = configure_env(monkeypatch, tmp_path)
        boot, servers, clients = install_fake_opencode(monkeypatch, fail_version=True)
        # Capture the real TaskControlServer instance to verify it was stopped.
        real_task_control = boot.TaskControlServer
        instances = []

        class CapturingTaskControl(real_task_control):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                instances.append(self)

        monkeypatch.setattr(boot, "TaskControlServer", CapturingTaskControl)
        hook = production.hook(cfg, host="127.0.0.1", port=WS_PORT)
        session = FakeSession(target_app="Notepad")

        await hook.session_ready(session, host="127.0.0.1", port=WS_PORT)

        assert session.of("runtime.ready") == []
        stopped = session.of("runtime.stopped")
        assert len(stopped) == 1 and stopped[0]["generation"] == 1
        assert "version" in stopped[0]["reason"].lower() or "health" in stopped[0]["reason"].lower()
        assert servers and servers[0].starts == 1 and servers[0].stops == 1
        assert clients and clients[0].closed_count == 1
        assert len(instances) == 1 and instances[0]._server is None
        assert hook.runtime is None
        # No token-bearing config remains.
        config_path = tmp_path / "data" / "runtime" / "config" / "opencode-config" / "opencode.json"
        assert not config_path.exists()

    asyncio.run(run())


def test_missing_task_control_is_a_clean_failure(monkeypatch, tmp_path):
    async def run():
        cfg, _ = configure_env(monkeypatch, tmp_path)
        closed_calls = []

        class DummyRuntime:
            def __init__(self, settings):
                self.settings = settings
                self.task_control = None
                self.desktop_state = None
                self.controller = None
                self.tasks = None
                self.notes = []

            async def close(self):
                closed_calls.append(True)

        async def fake_bootstrap(settings, **kwargs):
            return DummyRuntime(settings)

        monkeypatch.setattr(production, "bootstrap", fake_bootstrap)
        hook = production.hook(cfg, host="127.0.0.1", port=WS_PORT)
        session = FakeSession(target_app="Notepad")
        await hook.session_ready(session, host="127.0.0.1", port=WS_PORT)
        assert session.of("runtime.ready") == []
        stopped = session.of("runtime.stopped")
        assert len(stopped) == 1 and stopped[0]["generation"] == 1
        assert "task control" in stopped[0]["reason"]
        assert closed_calls == [True]
        assert hook.runtime is None

    asyncio.run(run())


def test_missing_endpoint_file_is_a_clean_failure(monkeypatch, tmp_path):
    async def run():
        missing = tmp_path / "nope" / "missing.json"
        cfg, _ = configure_env(monkeypatch, tmp_path, endpoint_path=missing)
        calls = []

        async def spy(settings, **kwargs):
            calls.append(True)
            raise AssertionError("bootstrap must not run without an endpoint")

        monkeypatch.setattr(production, "bootstrap", spy)
        hook = production.hook(cfg, host="127.0.0.1", port=WS_PORT)
        session = FakeSession(target_app="Notepad")
        await hook.session_ready(session, host="127.0.0.1", port=WS_PORT)
        assert calls == []
        assert session.of("runtime.ready") == []
        stopped = session.of("runtime.stopped")
        assert len(stopped) == 1 and "endpoint" in stopped[0]["reason"]
        assert hook.runtime is None

    asyncio.run(run())


def test_session_closed_suppresses_closed_transport_errors(monkeypatch, tmp_path):
    async def run():
        cfg, _ = configure_env(monkeypatch, tmp_path)
        boot, servers, clients = install_fake_opencode(monkeypatch)
        hook = production.hook(cfg, host="127.0.0.1", port=WS_PORT)
        session = FakeSession(target_app="Notepad")
        await hook.session_ready(session, host="127.0.0.1", port=WS_PORT)
        runtime = hook.runtime
        assert runtime is not None
        session.fail_emit = True
        await hook.session_closed(session)  # must not raise
        assert hook.runtime is None
        assert servers[0].stops == 1 and clients[0].closed_count == 1
        assert session.calls[-1] == ("stop", {})
        assert runtime.desktop_state.authorized is False
        # A second close is a no-op.
        await hook.session_closed(session)
        assert servers[0].stops == 1

    asyncio.run(run())


def test_cancellation_during_startup_cleans_up_and_releases_the_lock(monkeypatch, tmp_path):
    async def run():
        cfg, _ = configure_env(monkeypatch, tmp_path)
        boot = importlib.import_module("aivela.integration.bootstrap")
        started = asyncio.Event()
        servers = []

        class SlowServer(FakeServer):
            def __init__(self, config):
                super().__init__(config)
                servers.append(self)
                self.starts = 0
                self.stops = 0

            async def start(self):
                self.starts += 1
                started.set()
                await asyncio.Event().wait()  # never becomes healthy

            async def stop(self):
                self.stops += 1

        class Client(FakeClient):
            def __init__(self, base_url, password):
                super().__init__()
                self.closed_count = 0

            def check_version(self, health):
                pass

            async def aclose(self):
                self.closed_count += 1

        monkeypatch.setattr(boot, "OpenCodeServer", SlowServer)
        monkeypatch.setattr(boot, "OpenCodeClient", lambda base_url, password: Client(base_url, password))
        real_task_control = boot.TaskControlServer
        instances = []

        class CapturingTaskControl(real_task_control):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                instances.append(self)

        monkeypatch.setattr(boot, "TaskControlServer", CapturingTaskControl)
        calls = wrap_bootstrap(monkeypatch)
        hook = production.hook(cfg, host="127.0.0.1", port=WS_PORT)
        session = FakeSession(target_app="Notepad")
        task = asyncio.create_task(hook.session_ready(session, host="127.0.0.1", port=WS_PORT))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert calls and closed(calls[0][1]["task_store"])
        assert servers[0].starts == 1 and servers[0].stops == 1
        assert len(instances) == 1 and instances[0]._server is None
        assert hook.runtime is None and hook.active_session_id is None
        assert session.of("runtime.ready") == []
        stopped = session.of("runtime.stopped")
        assert len(stopped) == 1 and stopped[0]["generation"] == 1
        # The lock was released and a fresh generation can still start.
        fast_servers = []
        fast_clients = []

        class FastServer(FakeServer):
            def __init__(self, config):
                super().__init__(config)
                fast_servers.append(self)
                self.starts = 1
                self.stops = 0

            async def start(self):
                return None

            async def stop(self):
                self.stops += 1

        class FastClient(Client):
            def __init__(self, base_url, password):
                super().__init__(base_url, password)
                fast_clients.append(self)

        monkeypatch.setattr(boot, "OpenCodeServer", FastServer)
        monkeypatch.setattr(boot, "OpenCodeClient", lambda base_url, password: FastClient(base_url, password))
        await asyncio.wait_for(hook.session_ready(session, host="127.0.0.1", port=WS_PORT), 2)
        assert hook.generation == 2 and hook.runtime is not None
        assert len(session.of("runtime.ready")) == 1
        await hook.session_closed(session)
        assert fast_servers[0].stops == 1

    asyncio.run(run())


def test_env_flags_default_and_validation_and_provider_parsing(monkeypatch, tmp_path):
    monkeypatch.delenv("FREEFALL_PLANNER_BACKEND", raising=False)
    exe = tmp_path / "opencode.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setenv("FREEFALL_OPENCODE_BIN", str(exe))
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FREEFALL_DESKTOP_STATE", "true")
    monkeypatch.setenv("FREEFALL_TASK_CONTROL", "TRUE")
    cfg = SimpleNamespace(provider="deepseek:deepseek-chat", data_dir=str(tmp_path / "data"))
    parsed = production._parse_config(cfg)
    assert parsed.backend == "opencode"  # default only when the hook is loaded
    assert parsed.desktop_state is True and parsed.task_control is True
    assert parsed.provider == "deepseek" and parsed.model == "deepseek-chat"
    assert parsed.opencode_bin == str(exe)

    monkeypatch.setenv("FREEFALL_PLANNER_BACKEND", "native")
    monkeypatch.delenv("FREEFALL_OPENCODE_BIN")
    parsed = production._parse_config(SimpleNamespace(provider="", data_dir=str(tmp_path / "data")))
    assert parsed.backend == "native" and parsed.opencode_bin is None
    assert parsed.provider == "deepseek" and parsed.model == "deepseek-flash"

    monkeypatch.setenv("FREEFALL_PLANNER_BACKEND", "opencode-ish")
    with pytest.raises(ValueError, match="FREEFALL_PLANNER_BACKEND"):
        production._parse_config(cfg)
    monkeypatch.setenv("FREEFALL_PLANNER_BACKEND", "opencode")
    monkeypatch.delenv("AIVELA_OPENCODE_BIN", raising=False)
    monkeypatch.setattr(production, "_discover_opencode", lambda: None)
    with pytest.raises(ValueError, match="FREEFALL_OPENCODE_BIN"):
        production._parse_config(cfg)

    # Settings accepts provider/model, keeps unknown-field strictness, no key.
    s = Settings.from_config(
        {
            "planner_backend": "opencode",
            "provider": " deepseek ",
            "model": " deepseek-chat ",
            "task_control_enabled": True,
        }
    )
    assert s.provider == "deepseek" and s.model == "deepseek-chat" and s.planner_backend == "opencode"
    d = Settings.from_config({})
    assert d.planner_backend == "native" and d.provider == "deepseek" and d.model == "deepseek-flash"
    assert not hasattr(d, "api_key")
    with pytest.raises(ValueError, match="unknown settings"):
        Settings.from_config({"api_key": "sk-nope"})
    with pytest.raises(ValueError, match="provider"):
        Settings.from_config({"provider": "   "})
    with pytest.raises(ValueError, match="model"):
        Settings.from_config({"model": ""})


def test_invalid_backend_emits_stopped_without_bootstrap(monkeypatch, tmp_path):
    async def run():
        cfg, _ = configure_env(monkeypatch, tmp_path, backend="opencode-ish")
        calls = []

        async def spy(settings, **kwargs):
            calls.append(True)
            raise AssertionError("bootstrap must not run with an invalid backend")

        monkeypatch.setattr(production, "bootstrap", spy)
        hook = production.hook(cfg, host="127.0.0.1", port=WS_PORT)
        session = FakeSession(target_app="Notepad")
        await hook.session_ready(session, host="127.0.0.1", port=WS_PORT)
        assert calls == [] and session.of("runtime.ready") == []
        stopped = session.of("runtime.stopped")
        assert len(stopped) == 1 and "FREEFALL_PLANNER_BACKEND" in stopped[0]["reason"]

    asyncio.run(run())


def test_prepare_opencode_config_defaults_remain_compatible(tmp_path):
    path = prepare_opencode_config(
        tmp_path / "cfg",
        mcp_port=8765,
        mcp_token=TOKEN,
        mcp_python=sys.executable,
        expected_session="s_owner",
        task_control=(43210, "c" * 40),
    )
    assert path is not None and path.is_file()
    written = json.loads(path.read_text(encoding="utf-8"))
    env = written["mcp"]["aivela-desktop"]["environment"]
    assert env["FREEFALL_MCP_TOKEN"] == TOKEN
    assert env["FREEFALL_PORT"] == "8765"
    assert env["FREEFALL_MCP_EXPECTED_SESSION"] == "s_owner"
    assert env["AIVELA_TASK_CONTROL_PORT"] == "43210"
    assert env["AIVELA_TASK_CONTROL_TOKEN"] == "c" * 40
    # Default provider/model arguments are accepted on the base tree too.
    path2 = prepare_opencode_config(
        tmp_path / "cfg",
        mcp_port=8765,
        mcp_token=TOKEN,
        provider="deepseek",
        model="deepseek-flash",
    )
    assert path2 is not None and path2.is_file()
    # No MCP token: stale config removed.
    assert prepare_opencode_config(tmp_path / "cfg", mcp_port=None, mcp_token=None) is None
    assert not (tmp_path / "cfg" / "opencode.json").exists()


def test_brain_command_loads_the_aivela_runtime_hook():
    root = Path(__file__).resolve().parents[2]
    source = (root / "clients" / "windows-app" / "src" / "brain.rs").read_text(encoding="utf-8")
    assert 'cmd.env("FREEFALL_RUNTIME_HOOK", "aivela.integration.production:hook")' in source
    # The existing Aivela env flags stay wired.
    for name in (
        "FREEFALL_PLANNER_BACKEND",
        "FREEFALL_OPENCODE_BIN",
        "FREEFALL_DESKTOP_STATE",
        "FREEFALL_TASK_CONTROL",
        "FREEFALL_DATA_DIR",
        "FREEFALL_OWNER_TOKEN",
    ):
        assert f'"{name}"' in source


def test_opencode_is_discovered_when_the_bin_env_is_absent(monkeypatch, tmp_path):
    exe = tmp_path / "opencode.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.delenv("FREEFALL_OPENCODE_BIN", raising=False)
    monkeypatch.delenv("AIVELA_OPENCODE_BIN", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("PATHEXT", ".EXE;.CMD;.BAT")
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.delenv("ProgramFiles", raising=False)
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    assert Path(production._discover_opencode()).resolve() == exe.resolve()
    monkeypatch.setenv("FREEFALL_PLANNER_BACKEND", "opencode")
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path / "data"))
    parsed = production._parse_config(SimpleNamespace(provider="", data_dir=str(tmp_path / "data")))
    assert Path(parsed.opencode_bin).resolve() == exe.resolve()
    # An explicit AIVELA_OPENCODE_BIN override wins over PATH.
    other = tmp_path / "other" / "opencode.exe"
    other.parent.mkdir()
    other.write_bytes(b"MZ")
    monkeypatch.setenv("AIVELA_OPENCODE_BIN", str(other))
    assert production._discover_opencode() == str(other)


def test_missing_provider_key_stops_runtime_without_bootstrap(monkeypatch, tmp_path):
    async def run():
        cfg, _ = configure_env(monkeypatch, tmp_path)
        monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
        calls = []

        async def spy(settings, **kwargs):
            calls.append(True)
            raise AssertionError("bootstrap must not run without the provider key")

        monkeypatch.setattr(production, "bootstrap", spy)
        hook = production.hook(cfg, host="127.0.0.1", port=WS_PORT)
        session = FakeSession(target_app="Notepad")
        await hook.session_ready(session, host="127.0.0.1", port=WS_PORT)
        assert calls == []
        assert session.of("runtime.ready") == []
        stopped = session.of("runtime.stopped")
        assert len(stopped) == 1
        assert "MissingKey" in stopped[0]["reason"]
        assert "DEEPSEEK_API_KEY" in stopped[0]["reason"]
        assert hook.runtime is None

    asyncio.run(run())

def test_progress_query_phrasing_is_recognised_as_read_only():
    for text in (
        "What is the progress?",
        "how far is the task",
        "where are we?",
        "任务进度怎么样？",
        "还在跑吗",
        "any progress",
    ):
        assert production._looks_like_progress_query(text), text
    for text in (
        "Press the Press me button now",
        "type hello into the field",
        "open notepad",
        "stop pressing the button",
    ):
        assert not production._looks_like_progress_query(text), text
