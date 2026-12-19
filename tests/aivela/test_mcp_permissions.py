"""P1: the model sees only the registered tools, and every op is checked in
the bridge before it reaches the brain."""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from aivela.integration.bootstrap import (
    Settings,
    bootstrap,
    prepare_opencode_config,
    restricted_bridge,
)
from aivela.integration.mcp import (
    NEVER,
    PermissionDenied,
    RestrictedBridge,
    ToolPolicy,
    assert_restricted,
    build,
    mcp_tool_names,
    opencode_mcp_config,
    opencode_restriction_config,
    write_opencode_config,
)


def test_the_default_policy_registers_observe_act_and_stop_only():
    policy = ToolPolicy()
    assert policy.registered() == ("freefall_observe", "freefall_act", "freefall_stop")
    policy.validate("freefall_observe", {})
    policy.validate("freefall_act", {"lines": ['click @"Search"']})
    policy.validate("freefall_stop", {})
    # Point and decide are opt-in.
    wide = ToolPolicy(allow_point=True, allow_decide=True)
    assert wide.registered() == (
        "freefall_observe",
        "freefall_act",
        "freefall_stop",
        "freefall_point",
        "freefall_decide",
    )
    wide.validate("freefall_point", {"instruction": 'Click "Apply"'})
    wide.validate("freefall_decide", {"questions": [{"name": "q", "kind": "predicate"}]})


@pytest.mark.parametrize("name", NEVER)
def test_delegation_and_permission_tools_are_refused_by_name(name):
    with pytest.raises(PermissionDenied):
        ToolPolicy().validate(name, {})
    with pytest.raises(PermissionDenied):
        ToolPolicy(allow_point=True, allow_decide=True).validate(name, {})


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"lines": []},
        {"lines": "click"},
        {"lines": [""]},
        {"lines": [1]},
        {"lines": ["point \"click apply\""]},
        {"lines": ["set_mode drive"]},
        {"lines": ["run_task do everything"]},
        {"lines": ["decide {}"]},
        {"lines": ["click @a"] * 13},
    ],
)
def test_act_arguments_are_validated_not_trusted(args):
    with pytest.raises(PermissionDenied):
        ToolPolicy().validate("freefall_act", args)
    # Exactly the limit is fine.
    ToolPolicy().validate("freefall_act", {"lines": ["press enter"] * 12})


def test_observe_point_decide_arguments_are_validated():
    policy = ToolPolicy(allow_point=True, allow_decide=True)
    with pytest.raises(PermissionDenied):
        policy.validate("freefall_observe", {"extra": 1})
    with pytest.raises(PermissionDenied):
        policy.validate("freefall_point", {"instruction": "   "})
    with pytest.raises(PermissionDenied):
        policy.validate("freefall_decide", {"questions": [{"name": "q"}]})
    with pytest.raises(PermissionDenied):
        policy.validate("freefall_stop", {"force": True})
    with pytest.raises(PermissionDenied):
        policy.validate("freefall_act", "not an object")


def test_the_bridge_refuses_ops_the_policy_does_not_back():
    bridge = RestrictedBridge(ToolPolicy())
    bridge.inner.call = AsyncMock(return_value={"ok": True})
    for op in ("observe", "act", "stop"):
        assert asyncio.run(bridge.call(op)) == {"ok": True}
    bridge.inner.call.reset_mock()
    for op in ("run_task", "set_mode", "tasks", "task_status", "anything"):
        with pytest.raises(PermissionDenied):
            asyncio.run(bridge.call(op, text="x"))
    bridge.inner.call.assert_not_awaited()
    asyncio.run(bridge.close())


def test_the_server_registers_only_the_policy_tools():
    pipeline = RestrictedBridge(ToolPolicy())
    server = build(pipeline)
    assert mcp_tool_names(server) == ["freefall_act", "freefall_observe", "freefall_stop"]
    wide = build(RestrictedBridge(ToolPolicy(allow_point=True, allow_decide=True)))
    assert mcp_tool_names(wide) == [
        "freefall_act",
        "freefall_decide",
        "freefall_observe",
        "freefall_point",
        "freefall_stop",
    ]
    for name in NEVER:
        assert name not in mcp_tool_names(wide)
    asyncio.run(pipeline.close())


def test_the_bridge_is_strict_by_construction():
    bridge = RestrictedBridge(ToolPolicy(), expected_session="s_1")
    assert bridge.inner.strict is True and bridge.inner.expected_session == "s_1"
    assert restricted_bridge().inner.strict is True


TOKEN = "a" * 40
ABS_PYTHON = str(Path(sys.executable).resolve())


def test_the_opencode_mcp_command_runs_the_aivela_entry_with_an_absolute_interpreter():
    cfg = opencode_mcp_config(8766, TOKEN, python=ABS_PYTHON)
    assert cfg["mcp"]["aivela-desktop"]["command"] == [ABS_PYTHON, "-m", "aivela.integration.mcp_server"]
    # The default is this process's executable, and it is absolute.
    default = opencode_mcp_config(8766, TOKEN)["mcp"]["aivela-desktop"]["command"]
    assert Path(default[0]).is_absolute() and default[1:] == ["-m", "aivela.integration.mcp_server"]
    # A bare name is refused: no PATH lookup picks a different interpreter.
    with pytest.raises(ValueError):
        opencode_mcp_config(8766, TOKEN, python="python")


def test_the_old_public_freefall_entry_is_gone():
    blob = json.dumps(opencode_mcp_config(8766, TOKEN, python=ABS_PYTHON))
    assert "freefall.mcp" not in blob
    assert "aivela.integration.mcp_server" in blob


def test_the_expected_session_reaches_the_child_environment():
    cfg = opencode_mcp_config(8766, TOKEN, python=ABS_PYTHON, expected_session="s_app")
    env = cfg["mcp"]["aivela-desktop"]["environment"]
    assert env["FREEFALL_MCP_EXPECTED_SESSION"] == "s_app"
    without = opencode_mcp_config(8766, TOKEN, python=ABS_PYTHON)["mcp"]["aivela-desktop"]["environment"]
    assert "FREEFALL_MCP_EXPECTED_SESSION" not in without
    with pytest.raises(ValueError):
        opencode_mcp_config(8766, TOKEN, python=ABS_PYTHON, expected_session="   ")


GOOD_ENV = {
    "FREEFALL_MCP_STRICT": "1",
    "FREEFALL_MCP_TOKEN": TOKEN,
    "FREEFALL_PORT": "8766",
}


@pytest.mark.parametrize(
    "entry",
    [
        # The R0 bug: the public package entry, with a relative interpreter.
        {"command": ["python", "-m", "freefall.mcp"], "environment": GOOD_ENV},
        {"command": [ABS_PYTHON, "-m", "freefall.mcp"], "environment": GOOD_ENV},
        {"command": ["python", "-m", "aivela.integration.mcp_server"], "environment": GOOD_ENV},
        {
            "command": [ABS_PYTHON, "-m", "aivela.integration.mcp_server"],
            "environment": {**GOOD_ENV, "FREEFALL_PORT": "0"},
        },
        {
            "command": [ABS_PYTHON, "-m", "aivela.integration.mcp_server"],
            "environment": {**GOOD_ENV, "FREEFALL_MCP_TOKEN": "short"},
        },
        {
            "command": [ABS_PYTHON, "-m", "aivela.integration.mcp_server"],
            "environment": {**GOOD_ENV, "FREEFALL_MCP_EXPECTED_SESSION": " "},
        },
    ],
)
def test_an_invalid_desktop_mcp_entry_is_refused(entry):
    with pytest.raises(PermissionDenied):
        assert_restricted({"mcp": {"aivela-desktop": entry}})


def test_the_opencode_mcp_config_is_strict_and_the_restriction_closes_everything():
    mcp = opencode_mcp_config(8766, TOKEN)
    server = mcp["mcp"]["aivela-desktop"]
    assert server["environment"]["FREEFALL_MCP_STRICT"] == "1"
    assert server["environment"]["FREEFALL_PORT"] == "8766" and server["environment"]["FREEFALL_MCP_TOKEN"] == TOKEN
    with pytest.raises(ValueError):
        opencode_mcp_config(8766, "short")
    restriction = opencode_restriction_config()
    assert_restricted({**restriction, **mcp})  # the combination is allowed
    for name in ("shell", "bash", "write", "edit", "multiedit", "task"):
        assert restriction["tools"][name] is False
    for key in ("edit", "bash", "webfetch"):
        assert restriction["permission"][key] == "deny"


@pytest.mark.parametrize(
    "cfg",
    [
        {"tools": {"shell": True}},
        {"tools": {"write": True}},
        {"mcp": {"other": {}}},
        {"mcp": {"aivela-desktop": {"environment": {"FREEFALL_MCP_STRICT": "0"}}}},
        {"permission": {"edit": "allow"}},
        {"permission": {"*": "allow"}},
        {"tools": {"*": True}},
    ],
)
def test_a_configuration_that_reopens_permissions_is_refused(cfg):
    with pytest.raises(PermissionDenied):
        assert_restricted(cfg)


def test_write_opencode_config_writes_the_closed_config(tmp_path):
    mcp = opencode_mcp_config(8766, TOKEN)
    path = write_opencode_config(tmp_path, mcp)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["mcp"]["aivela-desktop"]["environment"]["FREEFALL_MCP_STRICT"] == "1"
    assert saved["tools"]["shell"] is False and saved["permission"]["bash"] == "deny"
    # An attempt to sneak a shell in through the caller's restriction is refused.
    with pytest.raises(PermissionDenied):
        write_opencode_config(tmp_path, mcp, restriction={"tools": {"shell": True}})


# ----------------------------------------------------------------- bootstrap


def test_the_native_default_wires_nothing_new(tmp_path):
    async def run():
        rt = await bootstrap(Settings(), config_dir=tmp_path / "c", workdir=tmp_path / "w", data_dir=tmp_path / "d")
        try:
            return rt
        finally:
            await rt.close()

    rt = asyncio.run(run())
    assert rt.server is None and rt.backend is None and rt.tasks is None and rt.journal is None


def test_an_unknown_setting_or_backend_is_refused():
    with pytest.raises(ValueError, match="planner_backend"):
        Settings.from_config({"planner_backend": "opencode-ish"})
    with pytest.raises(ValueError, match="unknown settings"):
        Settings.from_config({"desktop_state": True})
    s = Settings.from_config({"planner_backend": "opencode", "task_control_enabled": True})
    assert s.planner_backend == "opencode" and s.task_control_enabled and not s.desktop_state_enabled


# ------------------------------------------------------- R0 config ordering


def _fake_opencode(monkeypatch, events, *, fail: bool = False):
    """Bootstrap's OpenCode collaborators, recording when the child starts."""
    import importlib

    boot = importlib.import_module("aivela.integration.bootstrap")

    class FakeServer:
        def __init__(self, config):
            self.config = config
            self.base_url = "http://127.0.0.1:9"
            self.password = "pw"

        async def start(self):
            events.append(("config_written", (self.config.config_dir / "opencode.json").is_file()))
            if fail:
                raise RuntimeError("the child refused to start")
            return None

        async def stop(self):
            events.append(("stopped",))

    class FakeClient:
        def __init__(self, base_url, password):
            pass

        async def health(self):
            return {"healthy": True, "version": "1.19.6"}

        def check_version(self, health):
            pass

        async def aclose(self):
            pass

    monkeypatch.setattr(boot, "OpenCodeServer", FakeServer)
    monkeypatch.setattr(boot, "OpenCodeClient", FakeClient)
    return boot


def test_bootstrap_prepares_the_config_before_the_child_starts(tmp_path, monkeypatch):
    events = []
    boot = _fake_opencode(monkeypatch, events)
    exe = tmp_path / "opencode.exe"
    exe.write_bytes(b"MZ")
    captured = {}

    async def run():
        rt = await boot.bootstrap(
            Settings(planner_backend="opencode", opencode_bin=str(exe)),
            config_dir=tmp_path / "c",
            workdir=tmp_path / "w",
            data_dir=tmp_path / "d",
            mcp_port=8766,
            mcp_token=TOKEN,
            expected_session="s_app",
        )
        captured["rt"] = rt
        captured["mcp_config"] = rt.mcp_config
        captured["config"] = (tmp_path / "c" / "opencode-config" / "opencode.json").read_text(encoding="utf-8")
        await rt.close()

    asyncio.run(run())
    rt = captured["rt"]
    entry = json.loads(captured["config"])["mcp"]["aivela-desktop"]
    assert entry["command"][1:] == ["-m", "aivela.integration.mcp_server"]
    assert Path(entry["command"][0]).is_absolute()
    assert entry["environment"]["FREEFALL_MCP_EXPECTED_SESSION"] == "s_app"
    # The config existed before the spawn, and the token file is gone on exit.
    assert events[0] == ("config_written", True)
    assert ("stopped",) in events
    assert rt.expected_session == "s_app" and captured["mcp_config"] is not None
    assert not (tmp_path / "c" / "opencode-config" / "opencode.json").exists()


def test_a_failed_child_startup_leaves_no_token_config_behind(tmp_path, monkeypatch):
    events = []
    boot = _fake_opencode(monkeypatch, events, fail=True)
    exe = tmp_path / "opencode.exe"
    exe.write_bytes(b"MZ")

    async def run():
        with pytest.raises(RuntimeError, match="refused to start"):
            await boot.bootstrap(
                Settings(planner_backend="opencode", opencode_bin=str(exe)),
                config_dir=tmp_path / "c",
                workdir=tmp_path / "w",
                data_dir=tmp_path / "d",
                mcp_port=8766,
                mcp_token=TOKEN,
            )

    asyncio.run(run())
    assert events[0] == ("config_written", True)  # prepared first, then cleaned up
    assert not (tmp_path / "c" / "opencode-config" / "opencode.json").exists()


def test_prepare_opencode_config_replaces_stale_and_cleans_when_mcp_is_absent(tmp_path):
    d = tmp_path / "c"
    d.mkdir()
    stale = d / "opencode.json"
    stale.write_text(json.dumps({"mcp": {"old": {}}}), encoding="utf-8")
    written = prepare_opencode_config(d, mcp_port=8766, mcp_token=TOKEN, mcp_python=ABS_PYTHON)
    assert written == stale
    saved = json.loads(stale.read_text(encoding="utf-8"))
    assert saved["mcp"]["aivela-desktop"]["command"] == [ABS_PYTHON, "-m", "aivela.integration.mcp_server"]
    assert set(saved["mcp"]) == {"aivela-desktop"}
    # No MCP configured: another instance's config must not survive.
    assert prepare_opencode_config(d) is None
    assert not stale.exists()
