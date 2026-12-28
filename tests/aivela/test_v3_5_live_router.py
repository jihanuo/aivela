import asyncio
from types import SimpleNamespace

from aivela.integration.realtime_router import Observation, RealtimeRouter
from freefall.live.agent import LiveAgent
from freefall.server.session import HEADER
from test_v3_4_bound_ptt import fixture, gateway


def test_stale_plan_and_resume():
    async def run():
        writes = []
        started, release = asyncio.Event(), asyncio.Event()
        rows = [("华东", 100), ("华南", 120)]

        async def observe():
            return Observation(("book",), tuple(rows))

        async def classify(text, snapshot):
            if text == "统计华东":
                started.set()
                await release.wait()
            return text[-2:]

        async def dispatch(snapshot, region):
            writes.append(dict(snapshot.rows)[region])
            return "verified"

        router = RealtimeRouter(observe, classify, dispatch, lambda: True)
        first = asyncio.create_task(router.final("1", "统计华东"))
        await started.wait()
        assert await router.final("2", "改为华南") == "verified"
        release.set()
        assert await first == "superseded"
        router.takeover()
        rows[1] = ("华南", 95)
        assert await router.final("3", "统计华东") == "blocked"
        assert await router.final("4", "继续", resume=True) == "verified"
        assert await router.final("4", "改为华南") == "blocked"
        assert writes == [120, 95]
    asyncio.run(run())


def test_live_vad_local_partial_before_final():
    async def run():
        owner, model, controller, server, slot = fixture()
        owner.clock = SimpleNamespace(now=lambda: 1.)
        owner.live = LiveAgent(owner, SimpleNamespace(full_duplex=True), None, None)
        server.computer_use = gateway()
        await owner.send("a")

        async def partial(pcm):
            return "仅保留"

        async def final(pcm):
            return "仅保留第一行"

        owner.voice_turns.live_source = SimpleNamespace(
            identity=lambda: ("mic", "echo"), authorized=lambda live: live is owner.live,
            clean=lambda data: data, preview_local=partial, transcribe_local=final,
            reserve=lambda: dict(utterance_id="u1", command_id="c1", task_id="t1", revision=0,
                                 session_generation=1, source="live", intent="revise", mode=owner.mode,
                                 scope=owner.target_app, audio_seq_begin=1, draft=False))
        for i in range(1, 15):
            owner.media(HEADER.pack(2, 0., i) + b"\x10\x23" * 480)
            await asyncio.sleep(0)
        assert any(data.get("kind") == "partial" for _, data in owner.events)
        assert controller.bindings.binding(owner.id).frozen and not model.steers
        owner.media(HEADER.pack(2, .3, 15) + bytes(24000))
        await owner.transcription
        assert model.steers == [("t1", "仅保留第一行")]
    asyncio.run(run())
