"""R2/R3 bounded serial task queue: a second task for the same origin waits in
FIFO order and starts only after the active task is terminal (unit test with
fake controller/session; no model or desktop)."""

from __future__ import annotations

import asyncio
import types

import pytest

from aivela.integration.production import RuntimeHook, _RuntimeSlot

ORIGIN = "sess_queue_test"


class FakeController:
    def __init__(self):
        self.states = {}
        self.started = []
        self.on_terminal = None

    async def start(self, prompt, *, title=None, task_id=None, constraints=None):
        self.started.append((prompt, title))
        tid = task_id or f"t_started_{len(self.started)}"
        self.states[tid] = types.SimpleNamespace(status="running")
        return {"task_id": tid}


class FakeSession:
    def __init__(self):
        self.owner = True
        self.id = ORIGIN
        self.target_app = "notepad"
        self.mode = "background"
        self.closed = False
        self.task_submitter = None
        self.emitted = []

    async def emit(self, kind, **data):
        self.emitted.append((kind, data))


def _setup():
    hook = RuntimeHook(cfg=None)
    session = FakeSession()
    controller = FakeController()
    runtime = types.SimpleNamespace(
        controller=controller,
        settings=types.SimpleNamespace(planner_backend="opencode"),
    )
    slot = _RuntimeSlot(generation=1, session=session, session_id=ORIGIN)
    slot.runtime = runtime
    slot.ready.set()
    hook._active = slot
    return hook, slot, session, controller


def test_second_task_is_queued_instead_of_failing_busy():
    async def go():
        hook, slot, session, controller = _setup()
        controller.states["t1"] = types.SimpleNamespace(status="running")
        hook._install_task_router(slot, session, structured=True)
        assert callable(session.task_submitter)
        out1 = await session.task_submitter(session, "second task", mode="background", user=True)
        assert out1["state"] == "queued" and out1["queued_behind"] == "t1"
        assert out1["task_id"].startswith("q_")
        assert len(slot.queued) == 1 and slot.queued[0]["text"] == "second task"
        out2 = await session.task_submitter(session, "third task", mode="background", user=True)
        assert out2["state"] == "queued" and out2["queue_position"] == 2
        assert len(controller.started) == 0  # nothing started while t1 is active

    asyncio.run(go())


def test_queue_drains_fifo_only_after_terminal_and_progress_query_does_not_queue():
    async def go():
        hook, slot, session, controller = _setup()
        controller.states["t1"] = types.SimpleNamespace(status="running")
        hook._install_task_router(slot, session, structured=True)
        # A progress question while active stays read-only and does not queue.
        prog = await session.task_submitter(session, "what progress?", mode="background", user=True)
        assert prog.get("progress") and not slot.queued
        await session.task_submitter(session, "second task", mode="background", user=True)
        await session.task_submitter(session, "third task", mode="background", user=True)
        hook._install_queue_drain(slot, slot.runtime, session)
        # on_terminal while another task is still active does nothing.
        controller.on_terminal("t1")
        await asyncio.sleep(0.02)
        assert controller.started == []
        # Once terminal, the first queued task starts and the second stays queued.
        controller.states["t1"] = types.SimpleNamespace(status="done")
        controller.on_terminal("t1")
        await asyncio.sleep(0.05)
        assert len(controller.started) == 1
        prompt, title = controller.started[0]
        assert title == "second task" and "second task" in prompt and "Current mode: background" in prompt
        assert [item["text"] for item in slot.queued] == ["third task"]
        # Finish the second: the third starts next.
        for state in controller.states.values():
            state.status = "done"
        controller.on_terminal("t2")
        await asyncio.sleep(0.05)
        assert [t for _, t in controller.started] == ["second task", "third task"]
        assert slot.queued == []

    asyncio.run(go())


def test_queue_is_bounded_and_stop_wrapper_clears_it():
    async def go():
        hook, slot, session, controller = _setup()
        controller.states["t1"] = types.SimpleNamespace(status="running")
        hook._install_task_router(slot, session, structured=True)
        for i in range(4):
            out = await session.task_submitter(session, f"task {i}", mode="background", user=True)
            assert out["state"] == "queued"
        full = await session.task_submitter(session, "overflow", mode="background", user=True)
        assert full.get("error", "").startswith("Task queue is full")
        assert len(slot.queued) == 4

        async def stop(notify=True):
            return None

        session.stop = stop
        runtime = types.SimpleNamespace(
            computer_use=types.SimpleNamespace(emergency_stop=lambda reason="": None),
            controller=controller,
        )
        slot.runtime = runtime
        hook._install_stop_wrapper(slot, runtime, session)
        await session.stop()
        assert slot.queued == []

    asyncio.run(go())


def test_active_task_text_intents_route_to_control_not_queue():
    from aivela.integration.production import _task_intent

    assert _task_intent("pause") == ("pause", "")
    assert _task_intent("暂停一下") == ("pause", "")
    assert _task_intent("resume") == ("resume", "")
    assert _task_intent("继续") == ("resume", "")
    assert _task_intent("stop") == ("cancel", "")
    assert _task_intent("取消") == ("cancel", "")
    assert _task_intent("修改：改成英文并保存") == ("revise", "改成英文并保存")
    assert _task_intent("revise: make it shorter") == ("revise", "make it shorter")
    assert _task_intent("change it") == ("clarify", "")
    assert _task_intent("修改？") == ("clarify", "")
    assert _task_intent("open Notepad and type hello") is None
    assert _task_intent("what progress?") is None

    async def go():
        hook, slot, session, controller = _setup()
        calls = []

        class TaskControl:
            async def _control(self, op, request, request_id):
                calls.append((op, dict(request)))
                if op == "update":
                    controller.states["t1"].status = "updating"
                    return {"phase": "updating", "revision": 1}
                if op == "pause":
                    controller.states["t1"].status = "paused"
                    return {"phase": "paused", "revision": 0}
                controller.states["t1"].status = "cancelled"
                return {"phase": "cancelled", "revision": 0}

        slot.runtime.task_control = TaskControl()
        controller.states["t1"] = types.SimpleNamespace(status="running", revision=0)
        hook._install_task_router(slot, session, structured=True)
        out = await session.task_submitter(session, "暂停", mode="background", user=True)
        assert out["intent"] == "pause" and calls[-1][0] == "pause"
        assert calls[-1][1]["task_id"] == "t1" and calls[-1][1]["revision"] == 0
        out = await session.task_submitter(session, "修改：把标题改成 Hello", mode="background", user=True)
        assert out["intent"] == "revise" and calls[-1][0] == "update"
        assert calls[-1][1]["instruction"] == "把标题改成 Hello"
        out = await session.task_submitter(session, "stop", mode="background", user=True)
        assert out["intent"] == "cancel" and calls[-1][0] == "cancel"
        controller.states["t1"] = types.SimpleNamespace(status="running", revision=1)
        out = await session.task_submitter(session, "change it", mode="background", user=True)
        assert out["intent"] == "clarify" and out["state"] == "running"
        assert slot.queued == []  # control/clarify intents never become queued new tasks
        # A new real task still queues behind the active one.
        controller.states["t1"] = types.SimpleNamespace(status="running", revision=1)
        out = await session.task_submitter(session, "open Notepad and type hello", mode="background", user=True)
        assert out["state"] == "queued" and len(slot.queued) == 1

    asyncio.run(go())
