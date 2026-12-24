"""V3 WP-C Aivela-only wiring tests: closed visual tools in the MCP policy,
TaskControl dispatch/frozen guard and journal evidence flattening (metadata
only, never raw text/pixels)."""

from __future__ import annotations

import asyncio
import json
import types

import pytest

from aivela.integration.bootstrap import _journal_action_sink, _journal_prepare
from aivela.integration.mcp import PermissionDenied, STRUCTURED_TOOLS, ToolPolicy
from aivela.integration.task_control import TaskControlClient, TaskControlServer
from aivela.tasks.actions import ActiveWriteBindings
from aivela.tasks.journal import sanitize_evidence


def test_mcp_policy_registers_visual_tools_with_closed_args():
    assert "desktop_visual_locate" in STRUCTURED_TOOLS
    assert "desktop_visual_act" in STRUCTURED_TOOLS
    assert "desktop_visual_type" in STRUCTURED_TOOLS
    policy = ToolPolicy(structured=True)
    assert "desktop_visual_locate" in policy.registered()
    assert "desktop_visual_act" in policy.registered()
    assert "desktop_visual_type" in policy.registered()
    policy.validate("desktop_visual_locate", {"window_id": "win_1", "query": "Run"})
    policy.validate("desktop_visual_locate", {})
    policy.validate("desktop_visual_act", {
        "window_id": "win_1", "mark_id": "m1", "expected_capture_revision": 2,
        "verify": {"text_contains": "Done"},
    })
    policy.validate("desktop_visual_act", {
        "window_id": "win_1", "mark_id": "m1", "expected_capture_revision": 0,
    })
    policy.validate("desktop_visual_type", {
        "window_id": "win_1", "mark_id": "m1", "expected_capture_revision": 2,
        "text": "hello 你好", "verify": {"text_contains": "hello"},
    })
    for tool, payload in (
        ("desktop_visual_locate", {"window_id": "win_1", "query": "x" * 81}),
        ("desktop_visual_locate", {"window_id": "win_1", "screenshot": True}),
        ("desktop_visual_act", {"window_id": "win_1", "mark_id": "m1"}),  # missing revision
        ("desktop_visual_act", {"window_id": "win_1", "mark_id": "m1", "expected_capture_revision": -1}),
        ("desktop_visual_act", {"window_id": "win_1", "mark_id": "", "expected_capture_revision": 1}),
        ("desktop_visual_act", {"window_id": "win_1", "mark_id": "m1", "expected_capture_revision": True}),
        ("desktop_visual_act", {"window_id": "win_1", "mark_id": "m1", "expected_capture_revision": 1,
                                "verify": {"equals": "x"}}),
        ("desktop_visual_act", {"window_id": "win_1", "mark_id": "m1", "expected_capture_revision": 1,
                                "verify": {"text_contains": ""}}),
        ("desktop_visual_act", {"window_id": "win_1", "mark_id": "m1", "expected_capture_revision": 1,
                                "_allow_sensitive": True}),
        ("desktop_visual_act", {"window_id": "", "mark_id": "m1", "expected_capture_revision": 1}),
        ("desktop_visual_type", {"window_id": "win_1", "mark_id": "m1", "expected_capture_revision": 1}),
        ("desktop_visual_type", {"window_id": "win_1", "mark_id": "m1", "expected_capture_revision": 1, "text": ""}),
        ("desktop_visual_type", {"window_id": "win_1", "mark_id": "m1", "expected_capture_revision": 1,
                                 "text": "x" * 201}),
        ("desktop_visual_type", {"window_id": "win_1", "mark_id": "m1", "expected_capture_revision": 1,
                                 "text": "a\nb"}),
        ("desktop_visual_type", {"window_id": "win_1", "mark_id": "m1", "expected_capture_revision": 1,
                                 "text": "ok", "verify": {"equals": "ok"}}),
        ("desktop_visual_type", {"window_id": "win_1", "mark_id": "m1", "expected_capture_revision": 1,
                                 "text": "ok", "_allow_sensitive": True}),
    ):
        with pytest.raises(PermissionDenied):
            policy.validate(tool, payload)


class FakeVisualGateway:
    def __init__(self):
        self.calls = []

    async def visual_locate(self, ctx, *, window_id=None, query=None):
        self.calls.append(("locate", ctx.task_id, ctx.attempt_id, window_id, query))
        return {"status": "ok", "window_id": window_id or "win_1", "capture_revision": 3, "marks": []}

    async def visual_act(self, ctx, *, window_id, mark_id, expected_capture_revision, verify=None):
        self.calls.append(("act", ctx.task_id, ctx.attempt_id, window_id, mark_id,
                           expected_capture_revision, verify))
        return {"status": "verified", "verification": {"source": "visual_ocr", "status": "satisfied"}}

    async def visual_type(self, ctx, *, window_id, mark_id, expected_capture_revision, text, verify=None):
        self.calls.append(("type", ctx.task_id, ctx.attempt_id, window_id, mark_id,
                           expected_capture_revision, len(text), verify))
        return {"status": "verified", "verification": {"source": "visual_ocr", "status": "satisfied"}}


def test_taskcontrol_visual_ops_binding_events_and_frozen_guard():
    async def go():
        fake = FakeVisualGateway()
        bindings = ActiveWriteBindings()
        b = bindings.bind("s_vis", "t1", 4)
        runtime = types.SimpleNamespace(get=lambda task_id: types.SimpleNamespace(revision=4))
        server = TaskControlServer(runtime, bindings=bindings, expected_session="s_vis", computer_use=fake)
        await server.start()
        client = TaskControlClient("127.0.0.1", server.port, server.token, "s_vis")
        try:
            rd = await client.desktop_call("desktop_visual_locate", {"window_id": "win_1", "query": "Run"})
            assert rd["status"] == "ok" and rd["capture_revision"] == 3
            assert fake.calls[-1] == ("locate", "t1", b.attempt_id, "win_1", "Run")
            act = await client.desktop_call("desktop_visual_act", {
                "window_id": "win_1", "mark_id": "m2", "expected_capture_revision": 3,
                "verify": {"text_contains": "Done"},
            })
            assert act["status"] == "verified"
            assert fake.calls[-1] == ("act", "t1", b.attempt_id, "win_1", "m2", 3, {"text_contains": "Done"})
            typed = await client.desktop_call("desktop_visual_type", {
                "window_id": "win_1", "mark_id": "m3", "expected_capture_revision": 4,
                "text": "hello", "verify": {"text_contains": "hello"},
            })
            assert typed["status"] == "verified"
            assert fake.calls[-1] == ("type", "t1", b.attempt_id, "win_1", "m3", 4, 5, {"text_contains": "hello"})
            events = await client.events_since(0)
            assert any(e["kind"] == "entity.updated" and e["payload"]["op"] == "desktop_visual_locate"
                       for e in events["events"])
            # Frozen attempt: visual locate (read) still works, visual click/type are refused.
            bindings.freeze("t1")
            rd2 = await client.desktop_call("desktop_visual_locate", {"window_id": "win_1"})
            assert rd2["status"] == "ok"
            with pytest.raises(Exception):
                await client.desktop_call("desktop_visual_act", {
                    "window_id": "win_1", "mark_id": "m2", "expected_capture_revision": 4,
                })
            with pytest.raises(Exception):
                await client.desktop_call("desktop_visual_type", {
                    "window_id": "win_1", "mark_id": "m3", "expected_capture_revision": 4,
                    "text": "hello",
                })
        finally:
            await server.stop()

    asyncio.run(go())


class FakeJournal:
    def __init__(self):
        self.prepared = []
        self.executing = []
        self.verified = []

    def require_migrated(self):
        pass

    def action(self, action_id):
        return None

    def record_prepared(self, action_id, task_id, revision, operation, target_ref, evidence):
        self.prepared.append({"action_id": action_id, "task_id": task_id, "revision": revision,
                              "operation": operation, "target_ref": target_ref, "evidence": evidence})

    def mark_executing(self, action_id):
        self.executing.append(action_id)

    def mark_succeeded(self, action_id, evidence):
        pass

    def mark_verified(self, action_id, evidence):
        self.verified.append({"action_id": action_id, "evidence": evidence})


def test_journal_prepare_flattens_visual_evidence_without_text_or_pixels():
    journal = FakeJournal()
    record = {
        "action_id": "vis_001", "task_id": "t1", "task_revision": 4, "action": "visual_click",
        "entity_id": None, "status": "verified",
        "visual": {
            "mark_id": "m2", "mark_source": "ocr-text", "mark_kind": "text",
            "confidence": 0.95, "capture_revision": 3,
            "coordinate_space": "global_physical_px",
            "bbox": {"x": 130, "y": 140, "w": 60, "h": 20},
            "window_bounds": [100, 100, 240, 120], "sensitive": False, "label_length": 3,
            "text_length": 8,
        },
        "verification": {"status": "satisfied", "source": "visual_ocr", "matched_text": "Done"},
    }
    _journal_prepare(journal)(record)
    assert journal.prepared and journal.executing == ["vis_001"]
    ev = journal.prepared[0]["evidence"]
    assert journal.prepared[0]["operation"] == "desktop:visual_click"
    assert ev["count"] == 1 and ev["visual_mark_id"] == "m2"
    assert ev["visual_source"] == "ocr-text" and ev["visual_kind"] == "text"
    assert ev["visual_confidence"] == 0.95 and ev["visual_capture_revision"] == 3
    assert ev["visual_coordinate_space"] == "global_physical_px"
    assert ev["visual_bbox"] == [130, 140, 60, 20]
    assert ev["visual_text_length"] == 8
    assert "label" not in ev and "image" not in ev and "Run" not in json.dumps(ev)
    # The real journal sanitizer keeps the visual metadata keys.
    sanitized = json.loads(sanitize_evidence(ev))
    assert sanitized["visual_mark_id"] == "m2" and sanitized["visual_bbox"] == ["130", "140", "60", "20"]
    assert sanitized["visual_coordinate_space"] == "global_physical_px"
    # Terminal verified record uses the visual_ocr verification source.
    _journal_action_sink(journal)(record)
    assert journal.verified and journal.verified[-1]["evidence"]["source"] == "visual_ocr"
