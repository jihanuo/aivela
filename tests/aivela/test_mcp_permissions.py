"""P1: the model sees only the registered tools, and every op is checked in
the bridge before it reaches the brain."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from aivela.integration.bootstrap import Settings, bootstrap, restricted_bridge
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
