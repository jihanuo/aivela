"""V3 WP2 tests: intent schema, deterministic natural-language routing,
progress questions while a task continues, revision fencing, multi-task
clarification, negated commands, response generations and production routing
(all with deterministic fakes; no paid model or real desktop)."""

from __future__ import annotations

import asyncio
import types

import pytest

from aivela.integration.live_coordinator import (
    IntentSchemaError,
    LiveCoordinator,
    LiveIntent,
    classify_intent,
    parse_model_intent,
)
from aivela.integration.production import RuntimeHook, _RuntimeSlot
from freefall.audio.streaming import IncrementalPolicy, SpeechEvent


# ------------------------------------------------------------------ schema


def test_model_intent_schema_accepts_contract_and_rejects_bad_shapes():
    intent = parse_model_intent({
        "kind": "revise_task", "task_id": "task_01", "expected_revision": 2,
        "instruction": "第二份资料不要使用", "references": [], "needs_clarification": False,
    })
    assert intent.kind == "revise_task" and intent.task_id == "task_01" and intent.expected_revision == 2
    with pytest.raises(IntentSchemaError):
        parse_model_intent({"kind": "run_shell", "instruction": "x"})
    with pytest.raises(IntentSchemaError):
        parse_model_intent({"kind": "submit_task", "instruction": "x", "extra": 1})
    with pytest.raises(IntentSchemaError):
        parse_model_intent({"kind": "revise_task", "expected_revision": -1})
    with pytest.raises(IntentSchemaError):
        parse_model_intent({"kind": "submit_task", "instruction": "x", "references": "nope"})
    with pytest.raises(IntentSchemaError):
        parse_model_intent("not json")


def test_classifier_fast_controls_negation_and_natural_language():
    tasks = [{"task_id": "t1", "status": "running", "revision": 2, "title": "write report"}]
    assert classify_intent("stop", tasks).kind == "cancel"
    assert classify_intent("停止", tasks).kind == "cancel"
    assert classify_intent("please stop", tasks).kind == "cancel"
    # Negations never become cancel or a write intent.
    neg = classify_intent("don't stop", tasks)
    assert neg.kind == "answer" and "not stop" in neg.reply
    assert classify_intent("不要停止", tasks).kind == "answer"
    assert classify_intent("stop the timer", tasks).kind == "submit_task"
    assert classify_intent("pause", tasks).kind == "pause"
    assert classify_intent("继续", tasks).kind == "resume"
    # Status questions are read-only and can refer to the one active task.
    q = classify_intent("进度怎么样了？", tasks)
    assert q.kind == "query_status" and q.task_id == "t1" and q.expected_revision == 2
    assert classify_intent("what's the progress?", tasks).kind == "query_status"
    # Natural-language revisions/corrections.
    r = classify_intent("第二份资料不要使用", tasks)
    assert r.kind == "revise_task" and r.task_id == "t1" and r.instruction == "第二份资料不要使用"
    r2 = classify_intent("改成英文并保存", tasks)
    assert r2.kind == "revise_task" and r2.instruction == "英文并保存"
    r3 = classify_intent("先打开设置……不对，换一个", tasks)
    assert r3.kind == "revise_task" and "换一个" in r3.instruction
    assert classify_intent("change it", tasks).kind == "clarify"
    r4 = classify_intent("change it to make it shorter", tasks)
    assert r4.kind == "revise_task" and r4.instruction == "make it shorter"
    neg_del = classify_intent("不要删除这个文件", tasks)
    assert neg_del.kind == "revise_task" and neg_del.instruction == "不要删除这个文件"
    # Annotation references: missing reference asks for clarification; resolved does not.
    ann = classify_intent("这个在哪里？", tasks)
    assert ann.kind == "annotate" and ann.needs_clarification
    ann2 = classify_intent("这个在哪里？", tasks, references=[{"entity_id": "excel:book1:B5", "source": "selection"}])
    assert ann2.kind == "annotate" and not ann2.needs_clarification
    # Ambiguous target among multiple active tasks asks instead of picking latest.
    multi = [
        {"task_id": "t1", "status": "running", "revision": 0},
        {"task_id": "t2", "status": "paused", "revision": 3},
    ]
    amb = classify_intent("修改：改短一点", multi)
    assert amb.kind == "clarify" and amb.needs_clarification and "t1" in amb.instruction and "t2" in amb.instruction
    explicit = classify_intent("修订 t2：改短一点", multi)
    assert explicit.kind == "revise_task" and explicit.task_id == "t2" and explicit.expected_revision == 3


# ---------------------------------------------------------------- coordinator


class FakeState:
    def __init__(self, task_id, status="running", revision=0, title=""):
        self.task_id = task_id
        self.status = status
        self.revision = revision
        self.title = title


class FakeController:
    def __init__(self):
        self.states = {}
        self.updates = []
        self.controls = []
        self.status_calls = []

    async def status(self, task_id):
        self.status_calls.append(task_id)
        return {"progress": {"verified": 1, "actions": 3}, "control": {"status": self.states[task_id].status}}

    async def update(self, task_id, constraints, reason):
        self.updates.append((task_id, dict(constraints), reason))
        st = self.states[task_id]
        st.revision += 1
        st.status = "updating"
        return {"status": "updating", "revision": st.revision, "steer": {"applied": True}}

    async def confirm_plan(self, task_id, ok, note=""):
        st = self.states[task_id]
        if ok:
            st.status = "running"
        return {"status": st.status, "revision": st.revision}

    async def pause(self, task_id):
        self.controls.append(("pause", task_id))
        self.states[task_id].status = "paused"
        return {"status": "paused", "revision": self.states[task_id].revision}

    async def cancel(self, task_id):
        self.controls.append(("cancel", task_id))
        self.states[task_id].status = "cancelled"
        return {"status": "cancelled", "revision": self.states[task_id].revision}


class FakeTaskControl:
    def __init__(self, controller):
        self.controller = controller
        self.calls = []

    async def _control(self, op, request, request_id):
        self.calls.append((op, dict(request), request_id))
        st = self.controller.states[request["task_id"]]
        if op == "update":
            if request.get("revision") != st.revision:
                from aivela.tasks.actions import StaleRevision

                raise StaleRevision(f"stale revision {request.get('revision')} != {st.revision}")
            st.revision += 1
            st.status = "updating"
            return {"accepted": True, "phase": "updating", "revision": st.revision}
        if op == "pause":
            st.status = "paused"
        elif op == "cancel":
            st.status = "cancelled"
        return {"accepted": True, "phase": st.status, "revision": st.revision}


SESSION = types.SimpleNamespace(owner=True, closed=False, origin="s_live")


def test_query_status_answers_while_task_keeps_running():
    async def go():
        ctl = FakeController()
        ctl.states["t1"] = FakeState("t1", "running", 2)
        tc = FakeTaskControl(ctl)
        replies = []

        async def reply(text):
            replies.append(text)

        coord = LiveCoordinator(controller=ctl, task_control=tc)
        out = await coord.handle_text("进度怎么样了？", SESSION, reply_cb=reply)
        assert out["status"] == "ok" and out["intent"] == "query_status"
        assert "t1 is running" in out["reply"] and "verified actions: 1 of 3" in out["reply"]
        assert tc.calls == [] and ctl.states["t1"].status == "running"
        assert replies and "running" in replies[0]

    asyncio.run(go())


def test_natural_revision_updates_revision_and_stale_attempt_rejected():
    async def go():
        ctl = FakeController()
        ctl.states["t1"] = FakeState("t1", "running", 2)
        tc = FakeTaskControl(ctl)
        coord = LiveCoordinator(controller=ctl, task_control=tc)
        out = await coord.handle_text("第二份资料不要使用", SESSION)
        assert out["status"] == "ok" and out["intent"] == "revise_task" and out["revision"] == 3
        assert tc.calls[-1][0] == "update"
        assert tc.calls[-1][1]["task_id"] == "t1" and tc.calls[-1][1]["revision"] == 2
        assert tc.calls[-1][1]["instruction"] == "第二份资料不要使用"
        # A model intent that still carries the old revision is refused, not retargeted.
        stale = await coord.handle_model_output(
            {"kind": "revise_task", "task_id": "t1", "expected_revision": 2, "instruction": "use English"},
            SESSION,
        )
        assert stale["status"] == "stale" and len(ctl.updates) == 0 and len(tc.calls) == 1
        # Unknown task id from the model is refused.
        bad = await coord.handle_model_output(
            {"kind": "revise_task", "task_id": "task_999", "expected_revision": 0, "instruction": "x"},
            SESSION,
        )
        assert bad["status"] == "refused"

    asyncio.run(go())


def test_multi_task_ambiguous_reference_clarifies_and_explicit_target_works():
    async def go():
        ctl = FakeController()
        ctl.states["t1"] = FakeState("t1", "running", 0)
        ctl.states["t2"] = FakeState("t2", "running", 4)
        tc = FakeTaskControl(ctl)
        coord = LiveCoordinator(controller=ctl, task_control=tc)
        amb = await coord.handle_text("修改：改短一点", SESSION)
        assert amb["status"] == "clarify" and "t1" in amb["reply"] and "t2" in amb["reply"]
        assert tc.calls == [] and ctl.states["t1"].revision == 0 and ctl.states["t2"].revision == 4
        # Model output without a target among two tasks also clarifies.
        amb2 = await coord.handle_model_output({"kind": "cancel"}, SESSION)
        assert amb2["status"] == "clarify" and tc.calls == []
        # Explicit task id targets only that task.
        explicit = await coord.handle_model_output(
            {"kind": "revise_task", "task_id": "t2", "expected_revision": 4, "instruction": "make it shorter"},
            SESSION,
        )
        assert explicit["status"] == "ok" and explicit["task_id"] == "t2"
        assert len(tc.calls) == 1 and tc.calls[0][1]["task_id"] == "t2"
        assert ctl.states["t1"].revision == 0 and ctl.states["t2"].revision == 5

    asyncio.run(go())


def test_negated_stop_does_not_cancel_and_fast_stop_does():
    async def go():
        ctl = FakeController()
        ctl.states["t1"] = FakeState("t1", "running", 1)
        tc = FakeTaskControl(ctl)
        replies = []
        coord = LiveCoordinator(controller=ctl, task_control=tc)
        out = await coord.handle_text("don't stop", SESSION, reply_cb=replies.append)
        assert out["status"] == "ok" and out["intent"] == "answer" and "not stop" in out["reply"]
        assert tc.calls == [] and ctl.states["t1"].status == "running"
        out = await coord.handle_text("stop", SESSION, reply_cb=replies.append)
        assert out["status"] == "ok" and out["intent"] == "cancel"
        assert tc.calls[-1][0] == "cancel" and ctl.states["t1"].status == "cancelled"

    asyncio.run(go())


def test_late_answer_response_is_superseded_and_cannot_overwrite():
    async def go():
        gate = asyncio.Event()

        async def answerer(question, intent):
            await gate.wait()
            return "late answer"

        coord = LiveCoordinator(answerer=answerer)
        first = asyncio.create_task(coord.handle_text("why?", SESSION, active_tasks=[]))
        await asyncio.sleep(0)
        gen1 = coord.response_generation
        # The user asks a newer question/cancels before the first answer arrives.
        coord.cancel_response(gen1)
        second = asyncio.create_task(coord.handle_text("how are you?", SESSION, active_tasks=[]))
        await asyncio.sleep(0)
        second_gen = coord.response_generation
        gate.set()
        out = await first
        second_out = await second
        assert out["status"] == "superseded"
        assert coord.metrics.superseded_responses == 1
        assert second_out["status"] == "ok" and second_gen > gen1

    asyncio.run(go())


def test_untrusted_session_and_invalid_model_output_refused():
    async def go():
        ctl = FakeController()
        ctl.states["t1"] = FakeState("t1", "running", 0)
        tc = FakeTaskControl(ctl)
        coord = LiveCoordinator(controller=ctl, task_control=tc)
        out = await coord.handle_text("stop", types.SimpleNamespace(owner=False, closed=False))
        assert out["status"] == "refused" and tc.calls == []
        bad = await coord.handle_model_output({"kind": "pause", "task_id": "t1", "oops": True}, SESSION)
        assert bad["status"] == "refused" and bad["intent"] == "invalid_schema"
        # The model's task id only selects among trusted active tasks, never free text.
        ok = await coord.handle_model_output({"kind": "pause", "task_id": "t1"}, SESSION)
        assert ok["status"] == "ok" and tc.calls[-1][0] == "pause"

    asyncio.run(go())


def test_partial_and_stable_speech_never_delegate_but_final_does():
    async def go():
        submitted = []

        async def submit(text, session):
            submitted.append(text)
            return {"task_id": "t_new", "state": "active"}

        coord = LiveCoordinator(submit=submit)
        for kind in ("speech_started", "partial", "stable"):
            ev = SpeechEvent("s", "u1", 1, kind, "open notepad", generation=1)
            out = await coord.handle_speech_event(ev, SESSION, active_tasks=[])
            assert out["status"] == "ignored" and submitted == []
        # A correction final revises the active task instead of submitting a new one.
        ctl = FakeController()
        ctl.states["t1"] = FakeState("t1", "running", 0)
        tc = FakeTaskControl(ctl)
        coord2 = LiveCoordinator(controller=ctl, task_control=tc, submit=submit)
        ev = SpeechEvent("s", "u2", 2, "final", "先打开设置……不对，换一个", generation=2)
        out = await coord2.handle_speech_event(ev, SESSION)
        assert out["status"] == "ok" and out["intent"] == "revise_task"
        assert submitted == [] and tc.calls[-1][0] == "update"
        # A plain final delegates and returns immediately with a task id.
        ev2 = SpeechEvent("s", "u3", 1, "final", "open notepad and type hello", generation=2)
        out2 = await coord2.handle_speech_event(ev2, SESSION, active_tasks=[])
        assert out2["status"] == "ok" and out2["intent"] == "submit_task"
        assert submitted == ["open notepad and type hello"]

    asyncio.run(go())


# ------------------------------------------------------- production routing


class RouteController:
    def __init__(self):
        self.states = {"t1": types.SimpleNamespace(status="running", revision=2, title="report")}
        self.started = []
        self.on_terminal = None

    async def start(self, prompt, *, title=None, task_id=None, constraints=None):
        self.started.append((prompt, title))
        return {"task_id": "t2"}


class RouteSession:
    def __init__(self):
        self.owner = True
        self.id = "s_route"
        self.target_app = "notepad"
        self.mode = "background"
        self.closed = False
        self.task_submitter = None
        self.emitted = []

    async def emit(self, kind, **data):
        self.emitted.append((kind, data))


def test_production_router_handles_natural_revision_and_negated_stop():
    async def go():
        hook = RuntimeHook(cfg=None)
        session = RouteSession()
        controller = RouteController()
        tc = FakeTaskControl(controller)
        runtime = types.SimpleNamespace(
            controller=controller,
            task_control=tc,
            settings=types.SimpleNamespace(planner_backend="opencode"),
        )
        slot = _RuntimeSlot(generation=1, session=session, session_id="s_route")
        slot.runtime = runtime
        slot.ready.set()
        hook._active = slot
        hook._install_task_router(slot, session, structured=True)
        # Natural-language revision routes through the trusted task control entry.
        out = await session.task_submitter(session, "第二份资料不要使用", mode="background", user=True)
        assert out["intent"] == "revise_task" and out["task_id"] == "t1"
        assert tc.calls[-1][0] == "update" and tc.calls[-1][1]["instruction"] == "第二份资料不要使用"
        assert slot.queued == []
        # Negated stop is answered and never cancels.
        controller.states["t1"] = types.SimpleNamespace(status="running", revision=3)
        out = await session.task_submitter(session, "don't stop", mode="background", user=True)
        assert out["intent"] == "answer" and tc.calls[-1][0] != "cancel"
        assert any(k == "say" for k, _ in session.emitted)
        # Fast stop still works.
        out = await session.task_submitter(session, "please stop", mode="background", user=True)
        assert out["intent"] == "cancel" and tc.calls[-1][0] == "cancel"
        # A normal task still queues behind the active task.
        controller.states["t1"] = types.SimpleNamespace(status="running", revision=3)
        out = await session.task_submitter(session, "open Notepad and type hello", mode="background", user=True)
        assert out["state"] == "queued" and len(slot.queued) == 1

    asyncio.run(go())
