import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from freefall.server.session import HEADER, Session
from test_v3_4_bound_ptt import fixture, gateway, take


async def channel():
    owner, model, controller, server, slot = fixture()
    owner.live_starts, owner.cfg = 0, SimpleNamespace()
    owner.clock = SimpleNamespace(now=lambda: 1.)
    server.computer_use = gateway()
    await owner.send("first")
    await Session.live_start(owner, "aivela-local:1")
    assert owner.live is None
    capture = SimpleNamespace(identity=lambda: ("device", "reference"),
                              authorized=lambda s: s is owner, clean=lambda pcm: pcm,
                              transcribe_local=AsyncMock(return_value="仅保留华南订单"),
                              close=AsyncMock())
    slot.holder["live_capture_factory"] = lambda s: capture
    await Session.live_start(owner, "aivela-local:1")
    assert owner.live is not None
    return owner, model, controller, server, capture


async def speak(owner, seq):
    for i in range(seq, seq+15):
        owner.media(HEADER.pack(2, 0., i) + b"\x10\x23"*480)
        await asyncio.sleep(0)
    owner.media(HEADER.pack(2, .3, seq+15) + bytes(24000))
    if owner.transcription:
        await owner.transcription


def test_continuous_binding():
    async def run():
        owner, model, controller, server, capture = await channel()
        await speak(owner, 1)
        assert len(model.steers) == 1, owner.events[-3:]
        capture.transcribe_local.return_value = "改为华东订单"
        await speak(owner, 17)
        assert controller.states["t1"].revision == 2
        await take(owner, 2)
        await speak(owner, 33)
        assert len(model.steers) == 2 and controller.bindings.binding(owner.id).frozen
        await Session.live_stop(owner)
        capture.close.assert_awaited_once()
        assert owner.voice_turns.live_source is None
    asyncio.run(run())


def test_reference_loss_during_asr():
    async def run():
        owner, model, controller, server, capture = await channel()
        async def changed(pcm):
            capture.identity = lambda: ("other", "reference")
            return "仅保留华南订单"
        capture.transcribe_local = changed
        await speak(owner, 1)
        assert not model.steers and controller.bindings.binding(owner.id).frozen
        await Session.live_stop(owner)
    asyncio.run(run())


def test_reference_loss_on_final_refresh():
    async def run():
        owner, model, controller, server, capture = await channel()
        reads = []
        async def observe(ctx, window_id, limit):
            phase = owner.voice_turns.current.phase
            reads.append(phase)
            if phase == "submitting":
                capture.authorized = lambda _: False
        server.computer_use.observe = observe
        await speak(owner, 1)
        assert "recording" in reads and "submitting" in reads
        assert not model.steers and controller.bindings.binding(owner.id).frozen
        await Session.live_stop(owner)
    asyncio.run(run())
