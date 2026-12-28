"""Exercise the real backend and controller with an offline OpenCode transport."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aivela.integration.live_capture import LiveServices
from aivela.runtime.opencode.backend import OpenCodeBackend
from opencode_fakes import FakeClient
from test_v35_bound_live import fixture, gateway, Session, speak


async def setup(*texts):
    owner, _, controller, server, slot = fixture()
    owner.clock = SimpleNamespace(now=lambda: 1.)
    owner.live_starts, owner.cfg = 0, SimpleNamespace()
    client = FakeClient()
    client.prompt_async_v1 = AsyncMock()
    client.messages_v1 = AsyncMock(return_value=[])
    controller.backend = OpenCodeBackend(client, provider="local", model="test")
    gw = server.computer_use = gateway()
    gw.key = ("A", 1)
    gw.env.active_window = "A"
    gw.env.windows["A"] = object()
    gw.observe = AsyncMock(return_value={"task_view": {"window_status": "fresh"}})
    server._last_action_ok = lambda _: True
    audio = SimpleNamespace(identity=lambda: ("mic", 1), authorized=lambda s: s is owner,
                            clean=lambda pcm: pcm, capture_epoch=1, close=AsyncMock())
    streams = []
    def open_stream(session, turn, epoch):
        assert session == owner.id and epoch == 1
        stream = SimpleNamespace(preview_local=AsyncMock(return_value="正在查看"),
                                 transcribe_local=AsyncMock(return_value=texts[len(streams)]),
                                 close=AsyncMock(), cancel=AsyncMock())
        streams.append(stream)
        return stream
    slot.holder["live_capture_factory"] = LiveServices(lambda _: audio, SimpleNamespace(open=open_stream), True)
    await Session.live_start(owner, "aivela-local:1")
    assert owner.live
    return owner, controller, server, client, streams


def test_idle_to_steer_and_explicit_replan_same_opencode_session():
    async def run():
        owner, c, server, client, streams = await setup("新任务，查看表格", "改为华南订单")
        try:
            await speak(owner, 1)
            assert owner.live.task, owner.events[-3:]
            tid = owner.live.task
            await speak(owner, 17)
            assert c.states[tid].revision == 1, owner.events[-3:]
            old = c.bindings.binding(owner.id).attempt_id
            await owner.event("input.takeover", task_id=tid, revision=1, session_generation=1, reason="click")
            assert c.bindings.binding(owner.id).frozen
            await server._control("resume", dict(task_id=tid, revision=1, command_id="continue"), None)
            assert c.bindings.binding(owner.id).attempt_id != old
            calls = client.prompt_async_v1.await_args_list
            assert len(calls) == 3 and len({call.args[0] for call in calls}) == 1
            assert "查看表格" in calls[0].args[1] and "改为华南订单" in calls[1].args[1]
            assert "desktop_observe" in calls[2].args[1]
            assert any(k == "live.transcript" and not d["final"] for k,d in owner.events)
        finally:
            await Session.live_stop(owner)
            await c.backend.close()
        assert len(streams) == 2 and all(s.close.await_count == 1 for s in streams)
    asyncio.run(run())


def test_ambient_and_unbound_resume_cannot_start_idle_task():
    async def run():
        owner, c, _, client, streams = await setup("查看表格", "新任务，继续")
        try:
            await speak(owner, 1)
            await speak(owner, 17)
            assert len(streams) == 2 and not c.states and not client.prompt_async_v1.called
        finally:
            await Session.live_stop(owner)
            await c.backend.close()
    asyncio.run(run())


def test_backend_refusal_does_not_unfreeze():
    async def run():
        owner, model, controller, server, _ = fixture()
        await owner.send("first")
        server.freeze_input("t1", "user_takeover")
        model.resume = AsyncMock(return_value={"resumed": False, "status": "done"})
        result = await controller.resume("t1", target_ok=True, last_action_ok=True)
        assert not result["resumed"] and controller.bindings.binding(owner.id).frozen
    asyncio.run(run())


def test_media_gap_revokes_active_attempt_before_teardown():
    async def run():
        owner, c, _, _, _ = await setup("新任务，查看表格")
        try:
            await speak(owner, 1)
            live = owner.live
            owner.voice_turns.feed_live(19, bytes(960))
            assert live.revoked and not owner.voice_turns.live_ready()
            assert c.bindings.binding(owner.id).frozen
            assert "review" in c.states[live.task].pause_reasons
        finally:
            await Session.live_stop(owner)
            await c.backend.close()
    asyncio.run(run())


def test_live_can_start_fresh_after_done_but_not_adopt_external_work():
    async def run():
        owner, c, _, client, _ = await setup("新任务，查看表格", "新任务，查看标题")
        try:
            await speak(owner, 1)
            first = owner.live.task
            c._set(c.states[first], "done")
            await speak(owner, 17)
            second = owner.live.task
            assert second and second != first
            assert len(client.sessions) == 2
            owner.live.capture.audio.clean = lambda _: b""
            owner.voice_turns.feed_live(33, bytes(960))
            assert owner.live.revoked and c.bindings.binding(owner.id).frozen
        finally:
            await Session.live_stop(owner)
            await c.backend.close()
    asyncio.run(run())


def test_late_answer_for_superseded_prompt_is_not_a_completion():
    async def run():
        owner, c, _, client, _ = await setup("新任务，查看表格", "改为华南订单")
        try:
            await speak(owner, 1)
            await speak(owner, 17)
            state = c.backend._state(owner.live.task)
            old = [{"info":{"role":"user","id":"u1"}},
                   {"info":{"role":"assistant","id":"a1","parentID":"u1","finish":"stop"}}]
            client.messages_v1.return_value = old
            await asyncio.sleep(.35)
            assert not state.completion.is_set()
            client.messages_v1.return_value = old + [{"info":{"role":"user","id":"u2"}},
                {"info":{"role":"assistant","id":"a2","parentID":"u2","finish":"stop"}}]
            await asyncio.wait_for(state.completion.wait(), 2)
            assert state.status == "done"
        finally:
            await Session.live_stop(owner)
            await c.backend.close()
    asyncio.run(run())
