"""V2 WP3 wiring: structured MCP tools, task-control bridge, feature flags.

No real desktop, model or OpenCode child is started here; the real Cua Driver
path is covered by scripts/acceptance/v2_wp0_cua_probe.py.
"""

from __future__ import annotations

import asyncio
import json
import sys

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from aivela.integration import mcp_server
from aivela.integration.bootstrap import Settings, bootstrap, prepare_opencode_config
from aivela.integration.mcp import (
    STRUCTURED_TOOLS,
    PermissionDenied,
    RestrictedBridge,
    ToolPolicy,
    build,
    mcp_tool_names,
    opencode_mcp_config,
    opencode_restriction_config,
)
from aivela.integration.mcp import assert_restricted
from aivela.integration.production import _parse_config, _window_filter_for
from aivela.integration.task_control import TaskControlClient, TaskControlServer
from aivela.tasks.actions import ActionRefused, ActiveWriteBindings, NoActiveTask
from freefall.computer_use.contracts import (
    DriverCapabilities,
    SnapshotHandle,
    WindowInfo,
    WindowKey,
    WindowObservation,
)

ORIGIN = "s_app"


# ------------------------------------------------------------------ helpers


class FakeDispatch:
    def __init__(self):
        self.calls = []

    async def desktop_call(self, op, payload=None):
        self.calls.append((op, dict(payload or {})))
        return {"status": "ok", "op": op, "payload": payload or {}}


class StubGateway:
    def __init__(self):
        self.calls = []

    async def list_windows(self, ctx):
        self.calls.append(("list_windows", ctx))
        return {"status": "ok", "windows": []}

    async def observe(self, ctx, **kwargs):
        self.calls.append(("observe", ctx, kwargs))
        return {"status": "ok", "schema": "aivela.desktop.v2", "kwargs": kwargs}

    async def act(self, ctx, **kwargs):
        self.calls.append(("act", ctx, kwargs))
        return {"status": "verified", "kwargs": kwargs}

    async def read(self, ctx, **kwargs):
        self.calls.append(("read", ctx, kwargs))
        return {"status": "ok"}

    async def find(self, ctx, **kwargs):
        self.calls.append(("find", ctx, kwargs))
        return {"status": "ok", "candidates": []}

    async def verify(self, ctx, **kwargs):
        self.calls.append(("verify", ctx, kwargs))
        return {"status": "satisfied"}

    async def wait(self, ctx, **kwargs):
        self.calls.append(("wait", ctx, kwargs))
        return {"status": "satisfied"}

    async def subscribe(self, ctx, **kwargs):
        self.calls.append(("subscribe", ctx, kwargs))
        return {"status": "ok"}

    async def batch(self, ctx, **kwargs):
        self.calls.append(("batch", ctx, kwargs))
        return {"status": "completed", "verified_steps": []}


class BoomGateway(StubGateway):
    async def list_windows(self, ctx):
        from freefall.computer_use.contracts import DriverUnavailable

        raise DriverUnavailable("driver is gone")


class _Session:
    async def call(self, op, **args):
        return {"op": op, "ok": True}


def _client(server):
    return TaskControlClient("127.0.0.1", server.port, server.token, ORIGIN)


# ------------------------------------------------------------------ MCP policy


def test_structured_policy_registers_only_structured_tools_plus_stop():
    policy = ToolPolicy(structured=True)
    assert set(policy.registered()) == set(STRUCTURED_TOOLS) | {"freefall_stop"}
    assert "freefall_observe" not in policy.registered()
    assert "freefall_act" not in policy.registered()
    policy.validate("desktop_list", {})
    policy.validate("desktop_observe", {"window_id": "win_001", "limit": 10})
    policy.validate("desktop_find", {"window_id": "win_001", "role": "Button", "name": "Save"})
    policy.validate("desktop_act", {"entity_id": "el_001", "action": "invoke", "expected_state_revision": 1})
    policy.validate("desktop_verify", {"window_id": "win_001", "expect": [{"element": {"selector": {"role": "Document"}}}]})
    policy.validate("desktop_wait", {"window_id": "win_001", "expect": [{"window": {"exists": True}}], "timeout_ms": 500})
    policy.validate(
        "desktop_batch",
        {"actions": [{"entity_id": "el_001", "action": "invoke", "expect": {"field": "value", "equals": "x"}}]},
    )
    policy.validate("freefall_stop", {})


@pytest.mark.parametrize(
    "name,args",
    [
        ("desktop_act", {"action": "shell", "entity_id": "el_001"}),
        ("desktop_act", {"action": "invoke"}),
        ("desktop_act", {"action": "invoke", "entity_id": "el_001", "task_id": "t1"}),
        ("desktop_act", {"action": "invoke", "entity_id": "el_001", "revision": 3}),
        ("desktop_act", {"action": "invoke", "entity_id": "el_001", "args": "not-an-object"}),
        ("desktop_observe", {"window_id": "x", "limit": 999}),
        ("desktop_observe", {"window_id": "x", "unknown": 1}),
        ("desktop_batch", {"actions": []}),
        ("desktop_batch", {"actions": [{"action": "shell"}]}),
        ("desktop_batch", {"actions": [{"action": "invoke", "entity_id": "el_1", "task_id": "t1"}]}),
        ("desktop_verify", {"window_id": "w", "expect": []}),
        ("desktop_wait", {"window_id": "w", "expect": [{"window": {"exists": True}}], "timeout_ms": 999999}),
        ("desktop_subscribe", {"entity_id": "el_1", "ttl_ms": 10}),
        ("desktop_list", {"window_id": "w"}),
    ],
)
def test_structured_policy_rejects_bad_or_trust_injecting_args(name, args):
    with pytest.raises(PermissionDenied):
        ToolPolicy(structured=True).validate(name, args)


def test_structured_mcp_server_lists_and_forwards_tools():
    dispatch = FakeDispatch()
    pipeline = RestrictedBridge(ToolPolicy(structured=True), dispatch=dispatch, expected_session=ORIGIN)
    server = build(pipeline)
    names = set(mcp_tool_names(server))
    assert names == set(STRUCTURED_TOOLS) | {"freefall_stop"}

    async def run():
        async with create_connected_server_and_client_session(server) as mcp:
            listed = await mcp.list_tools()
            listed_names = {tool.name for tool in listed.tools}
            assert listed_names == names
            result = await mcp.call_tool("desktop_list", {})
            assert not result.isError
            result = await mcp.call_tool(
                "desktop_act",
                {"entity_id": "el_001", "action": "invoke", "expected_state_revision": 3},
            )
            assert not result.isError
        assert dispatch.calls == [
            ("desktop_list", {}),
            ("desktop_act", {"entity_id": "el_001", "action": "invoke", "expected_state_revision": 3}),
        ]

    asyncio.run(run())


def test_legacy_policy_cannot_use_structured_bridge_calls():
    dispatch = FakeDispatch()
    pipeline = RestrictedBridge(ToolPolicy(), dispatch=dispatch, expected_session=ORIGIN)
    with pytest.raises(PermissionDenied):
        asyncio.run(pipeline.desktop_call("desktop_list", {}))
    assert dispatch.calls == []
    # And the legacy server has no desktop tools.
    names = set(mcp_tool_names(build(pipeline)))
    assert "desktop_list" not in names and "freefall_observe" in names


def test_structured_bridge_without_dispatch_is_refused():
    pipeline = RestrictedBridge(ToolPolicy(structured=True), expected_session=ORIGIN)
    with pytest.raises(PermissionDenied):
        asyncio.run(pipeline.desktop_call("desktop_list", {}))


# ------------------------------------------------------------------ task-control entry


def test_task_control_desktop_ops_bind_task_from_origin_not_request():
    async def run():
        bindings = ActiveWriteBindings()
        gateway = StubGateway()
        server = TaskControlServer(
            object(),
            session=_Session(),
            bindings=bindings,
            expected_session=ORIGIN,
            computer_use=gateway,
        )
        await server.start()
        try:
            client = _client(server)
            # No active task binding -> refused before the gateway.
            with pytest.raises(NoActiveTask):
                await client.desktop_call("desktop_list", {})
            assert gateway.calls == []
            bindings.bind(ORIGIN, "t1", 0)
            out = await client.desktop_call("desktop_list", {})
            assert out["status"] == "ok"
            op, ctx = gateway.calls[-1]
            assert op == "list_windows" and ctx.task_id == "t1" and ctx.task_revision == 0
            # The model cannot smuggle a task id / revision through the payload.
            await client.desktop_call("desktop_act", {"task_id": "other", "task_revision": 99, "entity_id": "el_1", "action": "invoke"})
            op, ctx, kwargs = gateway.calls[-1]
            assert op == "act" and ctx.task_id == "t1" and ctx.task_revision == 0
            assert "task_id" not in kwargs and "task_revision" not in kwargs
            # A newer task revision is what the gateway sees.
            bindings.bind(ORIGIN, "t1", 2)
            await client.desktop_call("desktop_observe", {"window_id": "win_001"})
            op, ctx, kwargs = gateway.calls[-1]
            assert op == "observe" and ctx.task_revision == 2
        finally:
            await server.stop()

    asyncio.run(run())


def test_task_control_desktop_ops_unavailable_without_gateway_and_maps_driver_errors():
    async def run():
        bindings = ActiveWriteBindings()
        server = TaskControlServer(object(), session=_Session(), bindings=bindings, expected_session=ORIGIN)
        await server.start()
        try:
            client = _client(server)
            bindings.bind(ORIGIN, "t1", 0)
            with pytest.raises(ActionRefused):
                await client.desktop_call("desktop_list", {})
        finally:
            await server.stop()
        server2 = TaskControlServer(
            object(), session=_Session(), bindings=bindings, expected_session=ORIGIN, computer_use=BoomGateway()
        )
        await server2.start()
        try:
            with pytest.raises(ActionRefused) as exc:
                await _client(server2).desktop_call("desktop_list", {})
            assert "driver is gone" in str(exc.value)
        finally:
            await server2.stop()

    asyncio.run(run())


# ------------------------------------------------------------------ env + config


def test_mcp_server_structured_mode_needs_task_control(monkeypatch):
    monkeypatch.setattr(mcp_server, "_verify_endpoint", lambda port, token: None)
    base = {
        "FREEFALL_MCP_STRICT": "1",
        "FREEFALL_MCP_TOKEN": "t" * 40,
        "FREEFALL_PORT": "8766",
        "FREEFALL_MCP_EXPECTED_SESSION": ORIGIN,
        "AIVELA_TASK_CONTROL_PORT": "9",
        "AIVELA_TASK_CONTROL_TOKEN": "c" * 40,
    }
    bridge = mcp_server.bridge_from_env({**base, "AIVELA_COMPUTER_USE": "structured"})
    assert bridge.policy.structured is True
    assert set(bridge.policy.registered()) == set(STRUCTURED_TOOLS) | {"freefall_stop"}
    assert bridge.dispatch is not None
    # Without the task-control entry: refuse to start (no silent fallback).
    without = {k: v for k, v in base.items() if not k.startswith("AIVELA_TASK_CONTROL")}
    with pytest.raises(ValueError):
        mcp_server.bridge_from_env({**without, "AIVELA_COMPUTER_USE": "structured"})
    # Bad mode value: refused, not guessed.
    with pytest.raises(ValueError):
        mcp_server.bridge_from_env({**base, "AIVELA_COMPUTER_USE": "turbo"})
    # Default is the legacy surface.
    legacy = mcp_server.bridge_from_env(base)
    assert legacy.policy.structured is False
    assert "freefall_observe" in legacy.policy.registered()


def test_opencode_config_carries_structured_flag(tmp_path):
    cfg = opencode_mcp_config(
        8766, "t" * 40, python=sys.executable, expected_session=ORIGIN,
        task_control=(4321, "c" * 40), computer_use="structured",
    )
    env = cfg["mcp"]["aivela-desktop"]["environment"]
    assert env["AIVELA_COMPUTER_USE"] == "structured"
    assert_restricted({**opencode_restriction_config(), **cfg})
    legacy = opencode_mcp_config(
        8766, "t" * 40, python=sys.executable, expected_session=ORIGIN,
        task_control=(4321, "c" * 40), computer_use="legacy",
    )
    assert "AIVELA_COMPUTER_USE" not in legacy["mcp"]["aivela-desktop"]["environment"]
    with pytest.raises(ValueError):
        opencode_mcp_config(8766, "t" * 40, computer_use="weird")
    path = prepare_opencode_config(
        tmp_path, mcp_port=8766, mcp_token="t" * 40, mcp_python=sys.executable,
        expected_session=ORIGIN, task_control=(4321, "c" * 40), computer_use="structured",
    )
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["mcp"]["aivela-desktop"]["environment"]["AIVELA_COMPUTER_USE"] == "structured"


def test_settings_from_config_accepts_computer_use():
    s = Settings.from_config({"computer_use": "structured", "cua_driver_bin": "C:/x/cua-driver.exe"})
    assert s.computer_use == "structured" and s.cua_driver_bin == "C:/x/cua-driver.exe"
    assert Settings.from_config({}).computer_use == "legacy"
    with pytest.raises(ValueError):
        Settings.from_config({"computer_use": "auto"})


def test_production_parse_config_computer_use_flags(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEFALL_PLANNER_BACKEND", "opencode")
    monkeypatch.setenv("FREEFALL_OPENCODE_BIN", "C:/tools/opencode.exe")
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FREEFALL_COMPUTER_USE", "structured")
    monkeypatch.setenv("FREEFALL_CUA_DRIVER_BIN", "C:/tools/cua-driver.exe")

    class Cfg:
        provider = "deepseek:deepseek-flash"
        data_dir = str(tmp_path)

    rc = _parse_config(Cfg())
    assert rc.computer_use == "structured"
    assert rc.cua_driver_bin == "C:/tools/cua-driver.exe"
    monkeypatch.setenv("FREEFALL_COMPUTER_USE", "bogus")
    with pytest.raises(ValueError):
        _parse_config(Cfg())
    monkeypatch.delenv("FREEFALL_COMPUTER_USE")
    monkeypatch.delenv("FREEFALL_CUA_DRIVER_BIN")
    assert _parse_config(Cfg()).computer_use == "legacy"


def test_window_filter_authorizes_real_target_app_windows_only():
    class S:
        target_app = "notepad"

    allowed = _window_filter_for(S())
    target = WindowInfo(
        key=WindowKey("windows", "1", 4242, "100", "101", 1), title="无标题 - Notepad", app_name="Notepad.exe"
    )
    other = WindowInfo(
        key=WindowKey("windows", "1", 5555, "100", "202", 1), title="Chrome", app_name="chrome.exe"
    )
    own = WindowInfo(
        key=WindowKey("windows", "1", __import__("os").getpid(), "100", "303", 1),
        title="Aivela", app_name="aivela.exe",
    )
    assert allowed(target) is True
    assert allowed(other) is False
    assert allowed(own) is False

    class NoTarget:
        target_app = ""

    everything = _window_filter_for(NoTarget())
    assert everything(other) is True and everything(own) is False


# ------------------------------------------------------------------ bootstrap


class _MiniDriver:
    def __init__(self):
        self.generation = "mini-gen-1"
        self.capabilities = DriverCapabilities(structured=True, background=True, verification="readback", backend="mini")
        self.started = False
        self.closed = False

    async def start(self):
        self.started = True

    async def close(self):
        self.closed = True

    async def list_windows(self, scope=None):
        return []

    async def observe_window(self, window, **kwargs):
        return WindowObservation(
            handle=SnapshotHandle("mini", self.generation, window, None, None),
            sampled_monotonic_ns=0, completeness="complete", elements=[], source="mini",
        )

    async def invoke(self, window, target, action, args, **kwargs):
        return {"ok": True, "status": "sent"}

    async def verify(self, window, expect, **kwargs):
        return {"status": "unknown"}


def test_bootstrap_starts_and_closes_computer_use_gateway():
    async def run():
        driver = _MiniDriver()
        settings = Settings(planner_backend="native", computer_use="structured")
        rt = await bootstrap(settings, computer_use_driver=driver)
        assert rt.computer_use is not None
        assert driver.started is True
        status = rt.status()
        assert status["computer_use"]["enabled"] is True
        assert status["features"]["computer_use"]["mode"] == "structured"
        await rt.close()
        assert driver.closed is True
        assert rt.computer_use is None

    asyncio.run(run())


def test_bootstrap_legacy_has_no_computer_use_gateway():
    async def run():
        rt = await bootstrap(Settings(planner_backend="native"))
        assert rt.computer_use is None
        assert rt.status()["computer_use"]["enabled"] is False
        await rt.close()

    asyncio.run(run())
