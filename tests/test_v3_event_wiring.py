"""V3 event-stream wiring tests: Gateway presentation events include
attempt_id, TaskControl publishes control/task/entity events, mirrors
presentation events (only with attempt identity for action events) and serves
snapshot/events_since with resync through the authenticated loopback entry."""

from __future__ import annotations

import asyncio
import types

import pytest

from aivela.integration.task_control import TaskControlClient, TaskControlServer
from aivela.tasks.actions import ActiveWriteBindings
from freefall.computer_use.gateway import TaskContext
from freefall.computer_use.presentation import PresentationHub
from test_computer_use_v2 import FakeDriver, gateway, run


class FakeController:
    def __init__(self):
        self.states = {"t1": types.SimpleNamespace(status="running", revision=1, plan_confirmed=True, constraints={}, title="")}

    def progress(self, task_id):
        return {"verified": 0, "actions": 0}

    async def pause(self, task_id):
        self.states[task_id].status = "paused"
        return {"status": "paused"}

    async def cancel(self, task_id):
        self.states[task_id].status = "cancelled"
        return {"status": "cancelled"}

    async def stop_speaking(self, task_id):
        return {"status": self.states[task_id].status}


def test_gateway_presentation_action_events_carry_attempt_id():
    events = []

    async def go():
        gw, driver = gateway(on_presentation=events.append)
        ctx = TaskContext("t1", 0, origin="s_app", attempt_id="att-42", scope_generation=0)
        p = await gw.observe(ctx, window_id="win_001")
        doc = next(c for c in p["task_view"]["controls"] if c["role"] == "Document")
        r = await gw.act(ctx, action="set_value", entity_id=doc["entity_id"], args={"value": "abc"},
                         expected_state_revision=p["task_view"]["state_revision"],
                         verify={"field": "value", "equals": "abc"})
        assert r["status"] == "verified"
        started = [e for e in events if e["kind"] == "action.started"]
        result = [e for e in events if e["kind"] == "action.result"]
        assert started and result
        assert started[-1]["attempt_id"] == "att-42"
        assert result[-1]["attempt_id"] == "att-42"

    run(go())


def test_taskcontrol_events_snapshot_delta_resync_and_control_events():
    async def go():
        ctl = FakeController()
        runtime = types.SimpleNamespace(get=lambda task_id: types.SimpleNamespace(revision=1))
        server = TaskControlServer(runtime, controller=ctl, expected_session="s_evt")
        await server.start()
        client = TaskControlClient("127.0.0.1", server.port, server.token, "s_evt")
        try:
            snap = await client.events_snapshot()
            assert snap["schema_version"] == 1 and snap["seq"] == 0 and snap["events"] == []
            out = await client.pause("t1", 1)
            assert out["accepted"] is True and ctl.states["t1"].status == "paused"
            delta = await client.events_since(0)
            assert delta["resync_required"] is False
            kinds = [e["kind"] for e in delta["events"]]
            assert kinds == ["task.updated", "control.revoked"]
            assert all(e["task_id"] == "t1" and e["revision"] == 1 for e in delta["events"])
            revoked = delta["events"][1]
            assert revoked["payload"]["op"] == "pause" and revoked["payload"]["phase"] == "paused"
            # Empty delta after latest.
            empty = await client.events_since(delta["seq"])
            assert empty["resync_required"] is False and empty["events"] == []
            # Future cursor/trimmed ring requests resync with snapshot.
            gap = await client.events_since(999)
            assert gap["resync_required"] is True and gap["snapshot"]["seq"] == delta["seq"]
            # Validation of since is enforced through the authenticated entry.
            with pytest.raises(Exception):
                await client.events_since(-1)
        finally:
            await server.stop()

    asyncio.run(go())


def test_taskcontrol_mirrors_presentation_action_annotations_and_entity_reads():
    async def go():
        hub = PresentationHub(session_generation=5)
        env = types.SimpleNamespace(desktop_revision=0, scope_generation=0, window_index=lambda: [])
        observed = []

        class FakeGateway:
            def __init__(self):
                self.presentation = hub
                self.env = env

            async def observe(self, ctx, **kwargs):
                observed.append((ctx.task_id, ctx.attempt_id, kwargs))
                return {"status": "ok", "window_id": kwargs.get("window_id")}

        fake = FakeGateway()
        bindings = ActiveWriteBindings()
        b = bindings.bind("s_evt", "t1", 0)
        runtime = types.SimpleNamespace(get=lambda task_id: types.SimpleNamespace(revision=0))
        server = TaskControlServer(runtime, bindings=bindings, expected_session="s_evt", computer_use=fake)
        await server.start()
        client = TaskControlClient("127.0.0.1", server.port, server.token, "s_evt")
        try:
            # Structured read publishes entity.updated with the trusted binding task/revision.
            read = await client.desktop_call("desktop_observe", {"window_id": "win_1"})
            assert read["status"] == "ok" and observed and observed[0][0] == "t1"
            assert observed[0][1] == b.attempt_id
            # Presentation events: action events need attempt_id; annotation mirrored.
            hub.action_started(task_id="t1", task_revision=0, action_id="a1", action="set_value",
                               entity_id="el_1", window_id="win_1", state_revision=2, frame=(1, 2, 3, 4),
                               attempt_id="att-9")
            hub.action_result(task_id="t1", task_revision=0, action_id="a1", action="set_value",
                              status="verified", entity_id="el_1", window_id="win_1", state_revision=3,
                              frame=(1, 2, 3, 4), attempt_id="att-9")
            # Missing attempt id must not enter the unified stream as an execution event.
            hub.action_started(task_id="t1", task_revision=0, action_id="a2", action="click",
                               entity_id="el_1", window_id="win_1", state_revision=3, frame=(1, 2, 3, 4))
            hub.annotation_upsert(task_id="t1", task_revision=0, annotation_id="ann-1", entity_id="el_1",
                                  window_id="win_1", state_revision=3, frame=(1, 2, 3, 4), label="here",
                                  response_id="resp-1")
            await client.watch(since=0)  # triggers presentation mirroring
            delta = await client.events_since(0)
            events = delta["events"]
            kinds = [e["kind"] for e in events]
            assert "entity.updated" in kinds
            actions = [e for e in events if e["kind"] in ("action.started", "action.result")]
            assert [e["kind"] for e in actions] == ["action.started", "action.result"]
            assert all(e["attempt_id"] == "att-9" for e in actions)
            assert not any(e["payload"].get("action_id") == "a2" for e in actions)
            ann = next(e for e in events if e["kind"] == "annotation.upsert")
            assert ann["payload"]["annotation_id"] == "ann-1" and ann["payload"]["label"] == "here"
            seqs = [e["seq"] for e in events]
            assert seqs == list(range(1, len(events) + 1))
        finally:
            await server.stop()

    asyncio.run(go())
