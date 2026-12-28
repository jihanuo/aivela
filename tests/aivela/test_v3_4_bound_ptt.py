"""Production bound voice protocol with real session event and controller logic."""
import asyncio
import json
import random
import time
from types import SimpleNamespace

import pytest

from freefall.server.session import Session, HEADER
from freefall.live.agent import LiveAgent
from freefall.live.base import LiveEvent
from freefall.computer_use.context import ContextProjection
from aivela.tasks.actions import ActionRefused
from test_v3_3_command_routing import stack, status


def fixture():
    owner, model, controller, server, slot = stack()
    owner.audio = bytearray()
    owner.audio_overflow = False
    owner.live = owner.early = owner.transcription = None
    owner._ptt_partial_epoch = 0
    owner._ptt_partial_task = None
    owner.drop_audio = lambda: Session.drop_audio(owner)
    owner.feed_early = lambda _: None
    owner.guard_tripped = lambda: False
    owner.events = []
    owner.media = lambda raw: Session.media(owner, raw)
    async def emit(event, **data):
        owner.events.append((event, data))
    owner.emit = emit
    async def send(event, **data):
        return await Session.receive(owner, json.dumps({"type": event, "data": data}))
    owner.event = send
    return owner, model, controller, server, slot


async def begin(owner, uid="u1", task="t1", revision=0, **kwargs):
    data = dict(utterance_id=uid, command_id=f"v.{uid}", source="ptt", intent="revise", task_id=task,
                session_generation=1, revision=revision, mode=owner.mode, scope=owner.target_app,
                draft=False, audio_seq_begin=1)
    await owner.event("input.turn.begin", **{**data, **kwargs})


async def finish(owner, text, uid="u1"):
    async def transcribe(pcm):
        return text
    owner.transcribe = transcribe
    owner.media(HEADER.pack(2, 0., 1) + b"\x10\x23" * 2400)
    await owner.event("input.turn.end", utterance_id=uid)
    await owner.transcription


async def take(owner, revision=0):
    await owner.event("input.takeover", task_id="t1", revision=revision, session_generation=1, reason="click")


def test_hold_then_single_confirmed_revision():
    async def go():
        owner, model, c, server, slot = fixture()
        await owner.send("first")
        await begin(owner)
        snap = status(server)
        assert snap["capabilities"]["bound_ptt_v1"] and snap["task"]["pause_reasons"] == ["voice"]
        assert snap["task"]["dispatch_blocked"] and c.bindings.binding(owner.id).frozen
        assert owner.events[-1][0] == "turn.hold"
        await finish(owner, "只保留已付款行，先别保存")
        assert c.states["t1"].revision == 1 and not c.bindings.binding(owner.id).frozen
        assert owner.events[-1][1]["outcome"] == "submitted"
        await owner.event("input.turn.end", utterance_id="u1")
        assert len(model.steers) == 1 and len(model.prompts) == 1
    asyncio.run(go())


@pytest.mark.parametrize("text", ["可以", "继续", "别停", "改成一万二，不，十二万", "把停止写进去", "这个改一下"])
def test_ambiguous_or_quoted_final_never_dispatches(text):
    async def go():
        owner, model, c, server, slot = fixture()
        await owner.send("first")
        await begin(owner)
        await finish(owner, text)
        assert not model.steers and not model.interrupted
        assert owner.events[-1][1]["outcome"] == "draft"
        assert c.bindings.binding(owner.id).frozen
    asyncio.run(go())


def test_takeover_during_steer_prevents_rebind():
    async def go():
        owner, model, c, server, slot = fixture()
        await owner.send("first")
        model.steer_gate.clear()
        req = dict(task_id="t1", revision=0, instruction="只改草稿", command_id="change")
        pending = asyncio.create_task(server._control("update", req, None))
        await asyncio.sleep(0)
        await take(owner, 1)
        model.steer_gate.set()
        await pending
        assert status(server)["task"]["pause_reasons"] == ["user_takeover"]
        assert c.states["t1"].status == "paused" and c.bindings.binding(owner.id).frozen
    asyncio.run(go())


def test_cancelled_utterance_cannot_retarget_queued_task():
    async def go():
        owner, model, c, server, slot = fixture()
        await owner.send("first")
        await owner.send("queued")
        await begin(owner)
        await c.cancel("t1")
        await asyncio.sleep(0)
        await finish(owner, "仅保留华东")
        assert not model.steers and len(model.prompts) == 1
        assert status(server)["queue_paused"] and len(slot.queued) == 1
    asyncio.run(go())


def test_authoritative_live_requires_device_and_local_transcript():
    async def go():
        owner, model, c, server, slot = fixture()
        owner.clock = SimpleNamespace(now=lambda: 1.0)
        owner.live = LiveAgent(owner, SimpleNamespace(full_duplex=True), None, None, speak=True)
        played = []

        async def play(kind, audio):
            played.append(audio)

        owner.emit_media = play
        server.computer_use = gateway()
        await owner.send("a")
        assert status(server)["capabilities"]["live_steer_v1"] is False
        assert not (await owner.live.tool_act(["click 2 2"]))["ok"]
        assert not (await owner.live.tool_task("delegate", "modify another document"))["ok"]
        await owner.live._on_event(LiveEvent("transcript_in", text="stop", final=True))
        assert not model.interrupted
        await owner.live._on_event(LiveEvent("audio_out", audio=b"stale"))

        async def local(pcm):
            return "仅保留第一行"

        source = SimpleNamespace(
            identity=lambda: ("device1", "verified-echo-1"), authorized=lambda live: live is owner.live,
            clean=lambda pcm: pcm, transcribe_local=local,
            reserve=lambda: dict(utterance_id="live.1", command_id="change.1", task_id="t1",
                revision=0, session_generation=1, source="live", intent="revise", mode=owner.mode,
                scope=owner.target_app, audio_seq_begin=1, draft=False))
        owner.voice_turns.live_source = source
        assert status(server)["capabilities"]["live_steer_v1"]
        owner.media(HEADER.pack(2, 0., 1) + b"\x10\x23" * 2400)
        assert c.bindings.binding(owner.id).frozen
        await owner.live._on_event(LiveEvent("audio_out", audio=b"old reply"))
        await owner.live._on_event(LiveEvent("transcript_in", text="修改另一个目标", final=True))
        assert not model.steers and played == [b"stale"]
        owner.media(HEADER.pack(2, 0.1, 2) + bytes(24000))
        await owner.transcription
        assert model.steers == [("t1", "仅保留第一行")]
        await owner.live._on_event(LiveEvent("turn_complete"))
        await owner.live._on_event(LiveEvent("audio_out", audio=b"fresh"))
        assert played[-1] == b"fresh"
    asyncio.run(go())


def gateway():
    target = SimpleNamespace(key="target_A", writing=False, env=SimpleNamespace(windows={}))
    target.writer_in_flight = lambda _: target.writing
    target.capture_target = lambda: target.key
    target.target_matches = lambda anchor: anchor == target.key
    target.cancel_task_confirmations = lambda _: None
    return target


@pytest.mark.parametrize("scenario", ["cancel", "late_cancel", "device_gap", "change", "takeover", "manual"])
def test_cancel_or_changed_binding_never_reopens_a_writer(scenario):
    async def go():
        owner, model, c, server, slot = fixture()
        server.computer_use = gateway()
        await owner.send("first")
        await begin(owner)
        await owner.voice_turns.partial("先填一万二")
        assert not model.steers and c.bindings.binding(owner.id).frozen
        if scenario == "cancel":
            await owner.event("input.turn.cancel", utterance_id="u1")
            await owner.event("input.turn.end", utterance_id="u1")
            assert owner.transcription is None
        elif scenario == "late_cancel":
            gate = asyncio.Event()

            async def lagging(pcm):
                try:
                    await gate.wait()
                except asyncio.CancelledError:
                    return "改成十二万"

            owner.transcribe = lagging
            owner.media(HEADER.pack(2, 0., 1) + b"\x10\x23" * 2400)
            await owner.event("input.turn.end", utterance_id="u1")
            await asyncio.sleep(0)
            await owner.event("input.turn.cancel", utterance_id="u1")
            await owner.transcription
        elif scenario == "device_gap":
            owner.media(HEADER.pack(2, 0., 2) + b"\x10\x23" * 2400)
            await owner.event("input.turn.end", utterance_id="u1")
            assert owner.transcription is None
        else:
            if scenario == "takeover":
                await take(owner)
            elif scenario == "manual":
                await c.pause("t1")
            else:
                server.computer_use.key = "target_B"
            await finish(owner, "改成十二万")
        assert not model.steers and not model.interrupted
        assert c.bindings.binding(owner.id).frozen
        assert status(server)["task"]["pause_reasons"]
    asyncio.run(go())


@pytest.mark.parametrize("text", ["修改另一份合同", "帮我整理项目进度表", "北京明天天气怎么样？"])
def test_explicit_new_voice_intent_queues_without_classification(text):
    async def go():
        owner, model, c, server, slot = fixture()
        await owner.send("a")
        await begin(owner, intent="enqueue")
        await finish(owner, text)
        assert slot.queued[0]["text"] == text and not model.steers
        assert status(server)["task"]["revision"] == 0
    asyncio.run(go())


def test_same_revision_text_cannot_race_a_reserved_voice_update():
    async def go():
        owner, model, c, server, slot = fixture()
        await owner.send("first")
        await begin(owner)
        with pytest.raises(ActionRefused):
            await server._control("update", dict(task_id="t1", revision=0, command_id="text",
                                                  instruction="another instruction"), None)
        await finish(owner, "不要发送")
        assert model.steers == [("t1", "不要发送")]
        assert status(server)["task"]["revision"] == 1
    asyncio.run(go())


@pytest.mark.parametrize("text", ["现在到哪了", "进度", " "])
def test_local_query_does_not_resume_an_existing_pause(text):
    async def go():
        owner, model, c, server, slot = fixture()
        await owner.send("first")
        await c.pause("t1")
        await begin(owner)
        await finish(owner, text)
        assert status(server)["task"]["pause_reasons"] == ["manual"]
        assert c.bindings.binding(owner.id).frozen and not model.steers
    asyncio.run(go())


@pytest.mark.parametrize("text,terminal", [("停", "stopped"), ("全部停止", "stopped"),
                                           ("停止当前任务", "cancelled"), ("我来改", "paused")])
def test_bound_stop_scope_and_queue(text, terminal):
    async def go():
        owner, model, c, server, slot = fixture()
        await owner.send("first")
        await owner.send("second")
        await begin(owner)
        await finish(owner, text)
        assert c.states["t1"].status == terminal and len(model.prompts) == 1
        assert bool(slot.queued) == (terminal != "stopped")
        if terminal == "cancelled":
            assert slot.queue_paused
        if terminal == "paused":
            assert c.states["t1"].pause_reasons == {"user_takeover"}
        assert owner.events[-1][0] == "turn.transcript"
    asyncio.run(go())


def test_unconfirmed_numeric_conflict_is_a_draft():
    async def go():
        owner, model, c, server, slot = fixture()
        await owner.send("first")
        await begin(owner)
        await owner.voice_turns.partial("改成12000")
        await finish(owner, "改成120000")
        assert owner.events[-1][1]["outcome"] == "draft"
        assert not model.steers and c.bindings.binding(owner.id).frozen
    asyncio.run(go())


def test_idle_ptt_uses_explicit_task_and_never_reattaches():
    async def go():
        owner, model, c, server, slot = fixture()
        await begin(owner, task=None, revision=None, intent="enqueue")
        await finish(owner, "修改另一份合同")
        assert len(model.prompts) == 1 and status(server)["task"]["origin"] == "user"
        await begin(owner, "u2", task=None, revision=None, intent="enqueue")
        assert owner.events[-1][1]["outcome"] == "rejected"
        owner.media(HEADER.pack(2, .1, 2) + b"\x10\x20" * 2000)
        assert not owner.audio and not model.steers
    asyncio.run(go())


def test_takeover_blocks_late_resume_and_unknown_writes():
    async def go():
        owner, model, c, server, slot = fixture()
        server.computer_use = gateway()
        await owner.send("a")
        server.computer_use.writing = True
        await begin(owner)
        assert owner.events[-1][1]["writer_in_flight"]
        await take(owner)
        await owner.event("input.turn.cancel", utterance_id="u1")
        assert set(status(server)["task"]["pause_reasons"]) == {"unverified_write", "user_takeover"}
        with pytest.raises(ActionRefused):
            await server._control("resume", {"task_id": "t1", "revision": 0}, None)
        server.computer_use.writing = False
        gate = asyncio.Event()
        model.resume = lambda _: gate.wait()
        pending = asyncio.create_task(c.resume("t1", target_ok=True, last_action_ok=True))
        await asyncio.sleep(0)
        await take(owner)
        gate.set()
        assert not (await pending)["resumed"] and c.bindings.binding(owner.id).frozen
    asyncio.run(go())


def test_repeated_randomized_takeover_revision_and_stop_schedules():
    async def go():
        for seed in range(100):
            owner, model, c, server, slot = fixture()
            await owner.send("a")
            await begin(owner)
            rng = random.Random(seed)
            model.steer_gate.clear()
            final = asyncio.create_task(finish(owner, "改成草稿"))
            for _ in range(rng.randrange(4)):
                await asyncio.sleep(0)
            await take(owner)
            if rng.getrandbits(1):
                await owner.stop()
            model.steer_gate.set()
            await asyncio.gather(final, return_exceptions=True)
            binding = c.bindings.binding_for_task("t1")
            assert binding is None or binding.frozen, seed
            assert len(model.prompts) == 1 and len(model.steers) <= 1, seed
            assert c.states["t1"].status in ("stopped", "paused"), seed
    asyncio.run(go())


@pytest.mark.parametrize("event", ["move_pointer", "replaced", "sensitive"])
def test_pointer_reference_is_bound_at_onset_not_last_mouse_position(event):
    async def go():
        owner, model, c, server, slot = fixture()
        gw = gateway()
        gw.context = ContextProjection()
        gw.key = ("A", 1)
        record = SimpleNamespace(selected=False, secure=event == "sensitive", ambiguous=False,
                                 enabled=True, actions=["invoke"], fingerprint="first",
                                 frame=(5, 10, 80, 30), name="private text")
        gw.env.windows["A"] = SimpleNamespace(status="fresh", observed_at_ns=time.monotonic_ns(),
            entities={"el_001": record}, title="private document", state_revision=1)
        server.computer_use = gw
        await owner.send("first")
        await begin(owner, pointer_xy=[10, 20])
        owner.request_pointer = {"x": 499, "y": 581}
        if event == "replaced":
            record.fingerprint = "replacement"
        await finish(owner, "把这个改为草稿")
        if event == "move_pointer":
            assert "el_001" in model.steers[0][1] and "private" not in model.steers[0][1]
        else:
            assert not model.steers and owner.events[-1][1]["outcome"] == "draft"
    asyncio.run(go())


def test_changed_same_app_window_holds_fifo_before_next_automatic_start():
    async def go():
        owner, model, c, server, slot = fixture()
        server.computer_use = gateway()
        await owner.send("first")
        await owner.send("second")
        server.computer_use.key = "document_B"
        await c.cancel("t1")
        await asyncio.sleep(0)
        snap = status(server)
        assert snap["queue_paused"] and snap["queue"][0]["blocked"]
        with pytest.raises(ActionRefused):
            await server._control("queue_resume", {"command_id": "continue"}, None)
        assert len(model.prompts) == 1
    asyncio.run(go())


def test_resume_requires_explicit_control_fresh_observation_and_matching_attempt():
    async def go():
        owner, model, c, server, slot = fixture()
        gw = gateway()
        gw.key = ("A", 1)
        gw.env.windows = {"A": object()}
        gw.env.active_window = "A"
        observed = []

        async def observe(ctx, window_id, limit):
            observed.append(window_id)
            return {"task_view": {"window_status": "fresh"}}

        async def resume(tid):
            return {"resumed": True}

        model.resume = resume
        gw.observe = observe
        server.computer_use = gw
        server._last_action_ok = lambda _: True
        await owner.send("first")
        old = c.bindings.binding(owner.id).attempt_id
        await take(owner)
        await owner.event("input.takeover", task_id="t1", revision=0, session_generation=1, reason="scroll")
        await server._control("resume", {"task_id": "t1", "revision": 0, "command_id": "resume"}, None)
        assert observed == ["A"] and status(server)["task"]["pause_reasons"] == []
        assert status(server)["task"]["phase"] == "running"
        assert c.bindings.binding(owner.id).attempt_id != old
    asyncio.run(go())
