"""R0 entry: the environment selects the strict bridge, and the policy holds
on live MCP calls.

Offline: the real restricted bridge and MCP server over an in-memory control
channel with a scripted app session. Only ``Bridge._open_windows`` is replaced;
the endpoint/session handshake is exercised separately in the config tests.
No socket, model, capture or input. A local dry-run Session built here fails
the test.
"""

from __future__ import annotations

import asyncio
import json
from base64 import b64encode
from io import BytesIO
from types import SimpleNamespace

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image

import freefall.mcp as public_mcp
from aivela.integration import mcp_server
from aivela.integration.bootstrap import restricted_bridge
from aivela.integration.mcp import NEVER, ToolPolicy, build
from freefall.config import Config
from freefall.mcp import Bridge
from freefall.server import Hub

TOKEN = "a" * 40


def _env(**over):
    base = {
        "FREEFALL_MCP_STRICT": "1",
        "FREEFALL_MCP_TOKEN": TOKEN,
        "FREEFALL_PORT": "8766",
    }
    base.update({k: v for k, v in over.items() if v is not None})
    return base


# ------------------------------------------------------- environment binding


def test_the_entry_binds_to_the_endpoint_and_session_named_by_its_environment(monkeypatch, tmp_path):
    endpoint = tmp_path / "control-8766.json"
    monkeypatch.setattr(mcp_server, "socket_path", lambda port: endpoint)
    endpoint.write_text(json.dumps({"port": 8766, "token": TOKEN}), encoding="utf-8")
    bridge = mcp_server.bridge_from_env(_env(FREEFALL_MCP_EXPECTED_SESSION="s_app"))
    assert bridge.inner.strict is True
    assert bridge.inner.expected_session == "s_app"
    asyncio.run(bridge.close())


def test_a_token_that_does_not_match_the_endpoint_is_refused(monkeypatch, tmp_path):
    endpoint = tmp_path / "control-8766.json"
    monkeypatch.setattr(mcp_server, "socket_path", lambda port: endpoint)
    endpoint.write_text(json.dumps({"port": 8766, "token": "b" * 40}), encoding="utf-8")
    with pytest.raises(ValueError, match="another brain run"):
        mcp_server.bridge_from_env(_env())


def test_a_missing_endpoint_is_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(mcp_server, "socket_path", lambda port: tmp_path / "control-8766.json")
    with pytest.raises(ValueError, match="no brain endpoint"):
        mcp_server.bridge_from_env(_env())


@pytest.mark.parametrize(
    "over",
    [
        {"FREEFALL_MCP_STRICT": "0"},
        {"FREEFALL_MCP_STRICT": None},
        {"FREEFALL_MCP_TOKEN": "short"},
        {"FREEFALL_PORT": "0"},
        {"FREEFALL_MCP_EXPECTED_SESSION": " "},
    ],
)
def test_an_invalid_environment_is_refused_before_any_call(over):
    with pytest.raises(ValueError):
        mcp_server.bridge_from_env(_env(**over))


# ------------------------------------------------ live MCP calls, fake brain


class _AppSession:
    """The app's session in a brain, answering control ops without a screen."""

    def __init__(self, session_id):
        self.id = session_id
        self.calls = []
        buf = BytesIO()
        Image.new("RGB", (8, 6), "white").save(buf, "JPEG")
        self.jpeg = b64encode(buf.getvalue()).decode()

    async def call(self, op, **args):
        self.calls.append((op, args))
        if op == "observe":
            return {"jpeg": self.jpeg, "seq": 1, "label": "Listening", "mode": "dry-run", "tasks": []}
        if op == "act":
            return [f"ran {line}" for line in args["lines"]]
        if op == "stop":
            return {"stopped": True}
        raise ValueError(f"unexpected operation {op}")


class _Wire:
    """One direction of an in-memory connection."""

    def __init__(self):
        self.incoming = asyncio.StreamReader(limit=16 << 20)

    def write(self, data):
        self.incoming.feed_data(data)

    async def drain(self):
        pass

    def close(self):
        if not self.incoming.at_eof():
            self.incoming.feed_eof()


class _NoLocal:
    """A local dry-run Session: building one is the bug this module guards."""

    def __init__(self, *args, **kwargs):
        raise AssertionError("strict mode started a local session")


@pytest.fixture
def app(monkeypatch):
    state = {"session": _AppSession("s_app"), "tasks": []}

    async def fake_open_windows(path):
        to_brain, to_bridge = _Wire(), _Wire()
        hub = Hub(Config())
        hub.sessions.add(state["session"])
        state["tasks"].append(asyncio.create_task(hub.control(to_brain.incoming, to_bridge, token=None)))
        return to_bridge.incoming, to_brain, None

    monkeypatch.setattr(public_mcp, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(public_mcp, "Session", _NoLocal)
    monkeypatch.setattr(Bridge, "_open_windows", staticmethod(fake_open_windows))
    return state


async def _stop_brain(state):
    for task in state["tasks"]:
        task.cancel()
    await asyncio.gather(*state["tasks"], return_exceptions=True)


def _text(result) -> str:
    return " ".join(part.text for part in result.content if getattr(part, "text", None))


def test_the_policy_registers_only_its_tools_and_observe_answers(app):
    bridge = restricted_bridge(ToolPolicy(), expected_session="s_app")

    async def run():
        async with create_connected_server_and_client_session(build(bridge)) as client:
            listed = await client.list_tools()
            result = await client.call_tool("freefall_observe", {})
        return listed, result

    listed, result = asyncio.run(run())
    try:
        assert sorted(tool.name for tool in listed.tools) == ["freefall_act", "freefall_observe", "freefall_stop"]
        assert not result.isError
        assert app["session"].calls == [("observe", {})]
        assert result.content[1].mimeType == "image/jpeg"
    finally:
        asyncio.run(_stop_brain(app))


def test_a_brain_answer_for_another_session_is_refused_without_a_local_fallback(app):
    bridge = restricted_bridge(ToolPolicy(), expected_session="s_other")

    async def run():
        async with create_connected_server_and_client_session(build(bridge)) as client:
            return await client.call_tool("freefall_observe", {})

    result = asyncio.run(run())
    try:
        assert result.isError and "another app session" in _text(result)
        # The brain answered, but for another id: nothing was executed locally.
        assert app["session"].calls == [("observe", {})]
        assert bridge.inner.local is None
    finally:
        asyncio.run(_stop_brain(app))


def test_a_tool_the_policy_does_not_name_is_unknown_to_the_client(app):
    bridge = restricted_bridge(ToolPolicy())

    async def run():
        async with create_connected_server_and_client_session(build(bridge)) as client:
            listed = await client.list_tools()
            result = await client.call_tool("freefall_run_task", {"text": "do everything"})
        return listed, result

    listed, result = asyncio.run(run())
    try:
        names = {tool.name for tool in listed.tools}
        assert not (set(NEVER) & names)
        assert result.isError
        assert app["session"].calls == []  # no side effect behind the refusal
    finally:
        asyncio.run(_stop_brain(app))


def test_act_arguments_are_validated_and_stop_still_works(app):
    bridge = restricted_bridge(ToolPolicy())

    async def run():
        async with create_connected_server_and_client_session(build(bridge)) as client:
            bad = await client.call_tool("freefall_act", {"lines": ["set_mode drive"]})
            good = await client.call_tool("freefall_act", {"lines": ["press enter"]})
            stopped = await client.call_tool("freefall_stop", {})
        return bad, good, stopped

    bad, good, stopped = asyncio.run(run())
    try:
        assert bad.isError and "not allowed" in _text(bad)
        assert not good.isError and not stopped.isError
        assert app["session"].calls == [("act", {"lines": ["press enter"]}), ("stop", {})]
    finally:
        asyncio.run(_stop_brain(app))
