"""Production turn lifecycle with deterministic local UI observations."""
import asyncio
import time
from types import SimpleNamespace

import pytest

from freefall.computer_use.presentation import PresentationHub
from freefall.server.session import HEADER
from test_v3_4_bound_ptt import fixture, begin, gateway, take


@pytest.mark.parametrize("end", ["retract", "takeover", "cancel", "gap", "change", "draft", "stale", "ambiguous", "secure"])
def test_structured_partial_preview_never_dispatches(end):
    async def run():
        owner, model, controller, server, slot = fixture()
        gw = gateway()
        gw.key = ("w", 1)
        gw.presentation = PresentationHub()
        row = SimpleNamespace(name="地区", frame=(100, 50, 72, 30), secure=end == "secure",
                              ambiguous=False, enabled=True, fingerprint="x")
        window = SimpleNamespace(status="fresh", observed_at_ns=time.monotonic_ns(),
                                 state_revision=1, is_on_screen=True, minimized=False,
                                 entities={"el_001": row})
        if end == "stale":
            window.observed_at_ns -= 3_000_000_000
        if end == "ambiguous":
            window.entities["el_002"] = row
        gw.env.windows["w"] = window
        server.computer_use = gw
        await owner.send("first")
        await begin(owner, draft=end == "draft")
        turns = owner.voice_turns
        await turns.partial("请筛选地区")
        turns.current.ticket.stream.first_ns -= 200_000_000
        await turns.partial("请筛选地区")
        assert not gw.presentation.active_annotations()
        await turns.partial("请筛选地区列")
        annotations = gw.presentation.active_annotations()
        if end in {"draft", "stale", "ambiguous", "secure"}:
            assert not annotations
            return
        assert len(annotations) == 1
        assert annotations[0]["entity_id"] == "el_001"
        assert annotations[0]["kind"] == "pointer"
        assert "地区" not in str(annotations)
        if end == "retract":
            await turns.partial("请筛选地区列，不对")
        elif end == "takeover":
            await take(owner)
        elif end == "gap":
            assert turns.accept_frame(1, bytes(960))
            assert not turns.accept_frame(3, bytes(960))
        elif end == "change":
            gw.key = ("another", 1)
            await turns.partial("请筛选地区列中")
        else:
            await owner.event("input.turn.cancel", utterance_id="u1")
        assert not gw.presentation.active_annotations()
        assert controller.bindings.binding(owner.id).frozen
        assert not model.steers and len(model.prompts) == 1
    asyncio.run(run())


def test_clean_audio_or_drop_never_fall_back_to_raw():
    owner, *_ = fixture()
    sent = []
    owner.live = SimpleNamespace(feed_audio=sent.append)
    source = SimpleNamespace(identity=lambda: "mic", authorized=lambda _: True, reserve=lambda: None,
                             transcribe_local=lambda _: "", clean=lambda data: bytes(len(data)))
    owner.voice_turns.live_source = source
    packet = lambda seq: HEADER.pack(2, 0., seq) + b"xx" * 480
    owner.media(packet(1))
    owner.media(packet(3))
    source.clean = lambda _: b"bad"
    owner.media(packet(4))
    assert sent == [bytes(960)]


@pytest.mark.parametrize("scenario", ["cancel", "takeover", "two_fast_partials"])
def test_partial_uses_only_original_window_and_cancels_inflight_read(scenario):
    interrupt = scenario == "takeover"
    async def run():
        owner, model, controller, server, slot = fixture()
        gw = gateway()
        gw.key = ("bound", 1)
        gw.presentation = PresentationHub()
        ready = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def observe(ctx, window_id, limit):
            calls.append((ctx.task_id, ctx.task_revision, window_id, limit))
            ready.set()
            await release.wait()
            row = SimpleNamespace(name="地区", frame=(10, 10, 60, 20), secure=False,
                                  ambiguous=False, enabled=True, fingerprint="region")
            gw.env.windows[window_id] = SimpleNamespace(
                entities={"el_001": row}, observed_at_ns=time.monotonic_ns(), state_revision=1,
                status="fresh", is_on_screen=True, minimized=False)

        gw.observe = observe
        server.computer_use = gw
        await owner.send("first")
        await begin(owner)
        turns = owner.voice_turns
        ticket = turns.current.ticket
        await turns.partial("地区")
        await asyncio.wait_for(ready.wait(), 1)
        if interrupt:
            await take(owner)
        release.set()
        await asyncio.sleep(0)
        if not interrupt:
            assert ticket.stream.target is not None
            if scenario == "cancel":
                ticket.stream.first_ns -= 180_000_000
            await turns.partial("地区列")
            if scenario == "two_fast_partials":
                async with asyncio.timeout(1):
                    while not gw.presentation.active_annotations():
                        await asyncio.sleep(0.01)
            assert len(gw.presentation.active_annotations()) == 1
        await owner.event("input.turn.cancel", utterance_id="u1")
        await asyncio.gather(ticket.observer, return_exceptions=True)
        assert set(calls) == {("t1", 0, "bound", 1)}
        if scenario != "two_fast_partials":
            assert len(calls) == 1
        assert not gw.presentation.active_annotations() and not ticket.pending_hint
        assert not model.steers and controller.bindings.binding(owner.id).frozen

    asyncio.run(run())
