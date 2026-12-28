"""Isolated QA bridge from synthetic PCM through task control to private Excel."""
import asyncio
import base64
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/aivela"))
from test_v35_bound_live import channel, HEADER, Session, take


def speech(action, pcm=b""):
    return subprocess.check_output(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(Path(__file__).with_name("v35_pcm.ps1")), action],
        input=base64.b64encode(pcm)+b"\n", timeout=25)


async def exercise(router, book, observe):
    owner, model, controller, server, capture = await channel()
    samples = list(map(base64.b64decode, speech("generate").splitlines()))
    times, early = [], []
    process = await asyncio.create_subprocess_exec("powershell.exe", "-NoProfile", "-ExecutionPolicy",
        "Bypass", "-File", str(Path(__file__).with_name("v35_pcm.ps1")), "listen",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    async def recognize(pcm):
        process.stdin.write(base64.b64encode(pcm)+b"\n")
        await process.stdin.drain()
        return base64.b64decode(await asyncio.wait_for(process.stdout.readline(), 15)).decode()
    capture.transcribe_local = recognize
    gw = server.computer_use
    gw.env.active_window = "t"
    gw.env.windows["t"] = object()
    reads = []
    async def refresh(ctx, window_id, limit):
        reads.append((await observe()).rows[-1][1])
        return {"task_view": {"window_status": "fresh"}}
    gw.observe = refresh
    server._last_action_ok = lambda _: True
    model.resume = AsyncMock(return_value={"resumed": True})
    seq = 0
    try:
        assert (await asyncio.wait_for(process.stdout.readline(), 20)).strip() == b"ready"
        for i, pcm in enumerate(samples):
            before = len(reads)
            held = False
            end = None
            for offset in range(0, len(pcm)+28800, 960):
                seq += 1
                owner.media(HEADER.pack(2, seq*.02, seq)+pcm[offset:offset+960].ljust(960,b"\0"))
                if offset < len(pcm)//2 and controller.bindings.binding(owner.id).frozen and len(reads)>before:
                    held = True
                if owner.transcription and not owner.transcription.done() and end is None:
                    end = time.monotonic()
                await asyncio.sleep(.02)
            assert held and end is not None
            early.append(held)
            await owner.transcription
            assert controller.states["t1"].revision == i+1, owner.events[-3:]
            tid, text = model.steers[i]
            assert tid == "t1" and not controller.bindings.binding(owner.id).frozen
            assert await router.final(str(i), text) == "verified"
            times.append(round((time.monotonic()-end)*1000))
        await take(owner, 2)
        assert controller.bindings.binding(owner.id).frozen
        router.takeover()
        book.call(lambda app: setattr(book._book(app).Worksheets(1).Range("B3"), "Value", 95))
        assert await router.final("late", "改为华东订单") == "blocked"
        await server._control("resume", dict(task_id="t1", revision=2, command_id="resume"), None)
        assert reads[-1] == 95 and not controller.bindings.binding(owner.id).frozen
        assert await router.final("resume", "继续", resume=True) == "verified"
        return dict(vad_to_readback_ms=times, observed=reads, early_reads=early, revisions=2, pcm_rate=24000,
                    control="Session + TaskController, fixture planner, isolated Excel bridge")
    finally:
        process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), 5)
        except TimeoutError:
            process.kill()
            await process.wait()
        await Session.live_stop(owner)
