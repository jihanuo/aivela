"""The task backend: submit returns at once, events stay with their task,
steer is reported honestly, resume reads before it continues."""

import asyncio

import pytest

from aivela.runtime.opencode.backend import OpenCodeBackend
from aivela.runtime.opencode.client import OpenCodeError

from opencode_fakes import FakeClient, collect


async def _submitted(backend, text="write 10 records"):
    return await backend.submit(text, task_id="t1")


def test_submit_prompts_with_resume_then_replays_events_from_zero():
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        result = await _submitted(backend)
        # OpenCode 1.19.6: prompt first with resume=true, then subscribe with
        # after=0 so the durable events replay and no event is missed.
        kinds = [c[0] for c in client.calls]
        assert kinds.index("prompt") < kinds.index("open_events")
        assert client.prompts[0]["resume"] is True
        assert client.open_events_calls == [("ses_1", 0)]
        assert result["status"] == "running" and result["session_id"] == "ses_1"
        assert result["delivery"] == "steer" and result["message_id"] == "msg_1"
        assert client.responses["ses_1"].closed is False  # the listener keeps it
        await backend.close()

    asyncio.run(run())


def test_two_tasks_keep_their_events_to_themselves():
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        a = await backend.submit("task A", task_id="a")
        b = await backend.submit("task B", task_id="b")
        sa, sb = a["session_id"], b["session_id"]
        client.emit(sa, "session.next.step.started", {"step": "A1"})
        client.emit(sb, "session.next.step.started", {"step": "B1"})
        client.emit(sa, "session.next.tool.called", {"tool": "act", "n": 1})
        client.emit(sb, "session.next.tool.called", {"tool": "act", "n": 1})
        client.emit(sa, "session.idle")
        client.emit(sb, "session.idle")
        ea = await collect(backend.events("a"))
        eb = await collect(backend.events("b"))
        assert [e.data.get("step") for e in ea if e.kind == "session.next.step.started"] == ["A1"]
        assert [e.data.get("step") for e in eb if e.kind == "session.next.step.started"] == ["B1"]
        # Both saw their admitted prompt and their own idle, and only once.
        for events, sid in ((ea, sa), (eb, sb)):
            assert events[0].kind == "session.next.prompt.admitted"
            assert [e.kind for e in events].count("session.idle") == 1
            assert all(e.session_id == sid for e in events)
        assert (await backend.status("a"))["status"] == "done"
        assert (await backend.status("b"))["status"] == "done"
        await backend.close()

    asyncio.run(run())


def test_interrupt_ends_the_task_once_and_a_late_idle_cannot_revive_it():
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        a = await backend.submit("task A", task_id="a")
        sa = a["session_id"]
        result = await backend.interrupt("a")
        assert client.interrupts == [sa]
        assert result["status"] == "interrupted"
        state = backend._state("a")
        assert state.completion.is_set() and state.completion_notified
        # The server's idle for the aborted turn arrives late: nothing changes.
        client.emit(sa, "session.idle")
        await asyncio.sleep(0.05)  # the listener records it
        events = await collect(backend.events("a"))
        assert state.status == "interrupted" and state.outcome == {"status": "interrupted"}
        assert events[-1].kind == "session.idle"
        # Interrupting again is a no-op for the state (the server is asked again).
        again = await backend.interrupt("a")
        assert again["status"] == "interrupted"
        await backend.close()

    asyncio.run(run())


def test_steer_is_reported_as_queued_when_the_server_only_queues_it():
    async def run():
        client = FakeClient(steer_delivery="queue")
        backend = OpenCodeBackend(client)
        await backend.submit("task A", task_id="a")
        result = await backend.steer("a", "skip type B from now on")
        # A queued instruction is pending, not applied to the running plan.
        assert result["applied"] is False and result["status"] == "queued"
        assert result["revision"] == 1
        assert (await backend.status("a"))["steer"]["applied"] is False
        await backend.close()

    asyncio.run(run())


def test_steer_that_the_server_takes_is_applied():
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        await backend.submit("task A", task_id="a")
        result = await backend.steer("a", "skip type B from now on")
        assert result["applied"] is True and result["status"] == "applied"
        assert client.prompts[-1]["resume"] is True
        with pytest.raises(KeyError):
            await backend.steer("missing", "x")
        await backend.close()

    asyncio.run(run())


def test_resume_is_a_local_adapter_over_history():
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        a = await backend.submit("write 10 records", task_id="a")
        sa = a["session_id"]
        # The turn finished: nothing is sent again.
        client.history_only(sa, "session.idle")
        done = await backend.resume("a")
        assert done["resumed"] is False and done["reason"] == "already finished"
        assert len(client.prompts) == 1
        await backend.close()

        # The admitted prompt never reached idle: it is sent again, as a new
        # prompt in the same session, and the caller is told so.
        client = FakeClient()
        backend = OpenCodeBackend(client)
        b = await backend.submit("write 10 records", task_id="b")
        sb = b["session_id"]
        client.end_stream(sb)  # the listener ended the task as unknown
        await asyncio.sleep(0.05)
        resumed = await backend.resume("b")
        assert resumed["resumed"] is True and resumed["status"] == "running"
        assert resumed["resumed_from"] == "msg_1"
        again = client.prompts[-1]
        assert again["text"] == "write 10 records" and again["resume"] is True
        assert again["session_id"] == sb
        await backend.close()

        # Still working: the adapter reports it and sends nothing.
        client = FakeClient()
        backend = OpenCodeBackend(client)
        c = await backend.submit("write 10 records", task_id="c")
        sc = c["session_id"]
        client.status_map[sc] = {"type": "busy"}
        busy = await backend.resume("c")
        assert busy == {"task_id": "c", "status": "running", "resumed": False}
        assert len(client.prompts) == 1
        await backend.close()

    asyncio.run(run())


def test_a_finished_stream_is_completed_from_history():
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        a = await backend.submit("task A", task_id="a")
        sa = a["session_id"]
        client.emit(sa, "session.next.step.started", {"step": "1"})
        # The server goes away before the stream carries the idle event.
        client.history_only(sa, "session.idle")
        client.end_stream(sa)
        events = await collect(backend.events("a"))
        kinds = [e.kind for e in events]
        assert kinds[-1] == "session.idle"
        assert (await backend.status("a"))["status"] == "done"
        await backend.close()

    asyncio.run(run())


def test_a_finished_stream_without_an_idle_ends_unknown_not_done():
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        a = await backend.submit("task A", task_id="a")
        sa = a["session_id"]
        client.end_stream(sa)
        events = await collect(backend.events("a"))
        assert events and (await backend.status("a"))["status"] == "unknown"
        await backend.close()

    asyncio.run(run())


def test_status_reads_only_and_names_the_server_view():
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        a = await backend.submit("task A", task_id="a")
        sa = a["session_id"]
        client.status_map[sa] = {"type": "busy"}
        view = await backend.status("a")
        assert view["server"] == "busy" and view["admitted"] == 1
        before = len(client.calls)
        with pytest.raises(KeyError):
            await backend.status("never-submitted")
        assert len(client.prompts) == 1 and all(c[0] != "prompt" for c in client.calls[before:])
        await backend.close()

    asyncio.run(run())


async def _eventually(predicate, timeout=1.5, interval=0.01):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return predicate()


def test_real_step_ended_completes_after_status_is_not_busy():
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        a = await backend.submit("task A", task_id="a")
        sa = a["session_id"]
        client.status_map[sa] = {"type": "busy"}
        client.emit(sa, "session.next.step.started", {"step": "1"})
        client.emit(sa, "session.next.text.started")
        client.emit(sa, "session.next.text.ended", {"text": "done!"})
        client.emit(sa, "session.next.step.ended", {"finish": "stop"})
        await asyncio.sleep(0.1)
        state = backend._state("a")
        assert not state.completion.is_set()  # still listed busy
        client.status_map.clear()
        assert await _eventually(lambda: state.completion.is_set())
        assert state.status == "done" and state.outcome["finish"] == "stop"
        events = await collect(backend.events("a"))
        text = [e for e in events if e.kind == "session.next.text.ended"]
        assert text and text[0].data["text"] == "done!"
        await backend.close()

    asyncio.run(run())


def test_step_ended_with_tool_calls_keeps_running_until_the_next_step_ends():
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        a = await backend.submit("task A", task_id="a")
        sa = a["session_id"]
        client.emit(sa, "session.next.step.ended", {"finish": "tool-calls"})
        client.emit(sa, "session.next.tool.called", {"tool": "aivela-desktop_freefall_observe"})
        await asyncio.sleep(0.05)
        state = backend._state("a")
        assert not state.completion.is_set() and state.status == "running"
        client.emit(sa, "session.next.step.ended", {"finish": "stop"})
        assert await _eventually(lambda: state.completion.is_set())
        assert state.status == "done" and state.outcome["finish"] == "stop"
        await backend.close()

    asyncio.run(run())


def test_step_failed_and_session_error_fail_the_task():
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        a = await backend.submit("task A", task_id="a")
        sa = a["session_id"]
        client.emit(sa, "session.next.step.failed", {"error": "provider error"})
        assert await _eventually(lambda: backend._state("a").completion.is_set())
        assert backend._state("a").status == "failed"
        b = await backend.submit("task B", task_id="b")
        sb = b["session_id"]
        client.emit(sb, "session.error", {"error": "boom"})
        assert await _eventually(lambda: backend._state("b").completion.is_set())
        assert backend._state("b").status == "failed"
        await backend.close()

    asyncio.run(run())


def test_resume_detects_real_step_completion_and_failure_from_history():
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        a = await backend.submit("write 10 records", task_id="a")
        sa = a["session_id"]
        client.history_only(sa, "session.next.step.ended", {"finish": "stop"})
        done = await backend.resume("a")
        assert done == {"task_id": "a", "status": "done", "resumed": False, "reason": "already finished"}
        assert len(client.prompts) == 1
        await backend.close()

        client = FakeClient()
        backend = OpenCodeBackend(client)
        b = await backend.submit("write 10 records", task_id="b")
        sb = b["session_id"]
        client.history_only(sb, "session.next.step.failed", {"error": "boom"})
        failed = await backend.resume("b")
        assert failed["resumed"] is False and failed["status"] == "failed"
        assert len(client.prompts) == 1
        await backend.close()

    asyncio.run(run())


def test_a_finished_stream_is_completed_from_real_history_events():
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        a = await backend.submit("task A", task_id="a")
        sa = a["session_id"]
        client.emit(sa, "session.next.step.started", {"step": "1"})
        client.history_only(sa, "session.next.step.ended", {"finish": "stop"})
        client.end_stream(sa)
        events = await collect(backend.events("a"))
        assert events[-1].kind == "session.next.step.ended"
        assert (await backend.status("a"))["status"] == "done"
        await backend.close()

    asyncio.run(run())
