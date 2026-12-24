"""V3 Phase 1 WB-1 Aivela-only wiring tests: the closed Office tools through
the MCP tool policy and the authenticated loopback TaskControl entry (active
binding, frozen attempts, EventStream entity events). Shared Gateway/contract
tests live in tests/test_v3_office_gateway.py."""

from __future__ import annotations

import asyncio
import types

import pytest

from aivela.integration.mcp import PermissionDenied, STRUCTURED_TOOLS, ToolPolicy
from aivela.integration.task_control import TaskControlClient, TaskControlServer
from aivela.tasks.actions import ActiveWriteBindings


def test_mcp_policy_registers_closed_office_tools():
    assert "desktop_office_read" in STRUCTURED_TOOLS
    assert "desktop_office_act" in STRUCTURED_TOOLS
    policy = ToolPolicy(structured=True)
    assert "desktop_office_read" in policy.registered()
    assert "desktop_office_act" in policy.registered()
    policy.validate("desktop_office_read", {"app": "excel", "op": "read_selection"})
    policy.validate("desktop_office_act", {"app": "word", "op": "replace_paragraph",
                                           "args": {"index": 2, "text": "new"}, "expected_revision": 1})
    for tool, payload in (
        ("desktop_office_read", {"app": "excel", "op": "save", "args": {}}),
        ("desktop_office_act", {"app": "excel", "op": "write_range",
                                "args": {"sheet": "S", "address": "A1", "values": "x", "formula": "=1"}}),
        ("desktop_office_act", {"app": "powershell", "op": "read_selection"}),
        ("desktop_office_act", {"app": "excel", "op": "save", "expected_revision": -1}),
        ("desktop_office_read", {"app": "excel", "op": "save", "task_id": "forged"}),
    ):
        with pytest.raises(PermissionDenied):
            policy.validate(tool, payload)


class FakeOfficeGateway:
    def __init__(self):
        self.calls = []

    async def office_read(self, ctx, *, app, op, args=None):
        self.calls.append(("read", ctx.task_id, ctx.attempt_id, app, op, args))
        return {"status": "ok", "app": app, "op": op}

    async def office_act(self, ctx, *, app, op, args=None, expected_revision=None):
        self.calls.append(("act", ctx.task_id, ctx.attempt_id, app, op, args, expected_revision))
        return {"status": "verified", "office": {"op": op}}


def test_taskcontrol_office_ops_binding_frozen_and_events():
    async def go():
        fake = FakeOfficeGateway()
        bindings = ActiveWriteBindings()
        b = bindings.bind("s_off", "t1", 2)
        runtime = types.SimpleNamespace(get=lambda task_id: types.SimpleNamespace(revision=2))
        server = TaskControlServer(runtime, bindings=bindings, expected_session="s_off", computer_use=fake)
        await server.start()
        client = TaskControlClient("127.0.0.1", server.port, server.token, "s_off")
        try:
            rd = await client.desktop_call("desktop_office_read", {"app": "excel", "op": "summary"})
            assert rd["status"] == "ok" and fake.calls[-1][:5] == ("read", "t1", b.attempt_id, "excel", "summary")
            act = await client.desktop_call("desktop_office_act", {
                "app": "word", "op": "replace_paragraph", "args": {"index": 1, "text": "x"},
                "expected_revision": 0,
            })
            assert act["status"] == "verified"
            assert fake.calls[-1][3:7] == ("word", "replace_paragraph", {"index": 1, "text": "x"}, 0)
            events = await client.events_since(0)
            assert any(e["kind"] == "entity.updated" and e["payload"]["op"] == "desktop_office_read"
                       for e in events["events"])
            # Frozen attempt: reads still work, writes are refused at the trusted entry.
            bindings.freeze("t1")
            rd = await client.desktop_call("desktop_office_read", {"app": "word", "op": "read_selection"})
            assert rd["status"] == "ok"
            with pytest.raises(Exception):
                await client.desktop_call("desktop_office_act", {"app": "excel", "op": "save"})
        finally:
            await server.stop()

    asyncio.run(go())
