"""Owner handshake + real WebSocket PCM + TaskControl; synthetic audio, ASR and model."""
import asyncio
from contextlib import asynccontextmanager
import json
import multiprocessing
import os
from pathlib import Path
import secrets
import sys
import tempfile

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from v3_3_native_routing import OfflineHook, Config, Hub
from freefall.server import owner_proof, OWNER_APP_ROLE, OWNER_BRAIN_ROLE
from freefall.server.session import HEADER
from aivela.integration.task_control import TaskControlClient


async def serve_fixture(pipe, token):
    cfg = Config(provider="fake:demo", decider="local", stt="off")
    class FixtureHook(OfflineHook):
        async def session_ready(self, session, **kwargs):
            async def transcribe(pcm):
                assert len(pcm) == 4800
                return "只保留已付款行，先别保存"
            session.transcribe = transcribe
            await super().session_ready(session, **kwargs)

    hook = FixtureHook(cfg=cfg)
    hub = Hub(cfg, token, session_hook=hook)
    async with serve(hub.websocket, "127.0.0.1", 0, origins=[None]) as server:
        pipe.send(server.sockets[0].getsockname()[1])
        while not pipe.poll():
            await asyncio.sleep(.02)
        pipe.recv()
        pipe.send((len(hook.model.prompts), len(hook.model.steers)))


def child(pipe, token):
    asyncio.run(serve_fixture(pipe, token))


@asynccontextmanager
async def fixture_process(token):
    context = multiprocessing.get_context("spawn")
    reader, writer = context.Pipe()
    proc = context.Process(target=child, args=(writer, token))
    proc.start()
    writer.close()
    try:
        while not reader.poll():
            await asyncio.sleep(.02)
        yield reader.recv()
        reader.send("close")
        while not reader.poll():
            await asyncio.sleep(.02)
        assert reader.recv() == (1, 1)
    finally:
        reader.close()
        proc.join(timeout=3)
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=3)
    assert proc.exitcode == 0


async def exercise(result):
    token, nonce = secrets.token_hex(32), secrets.token_hex(16)
    async with fixture_process(token) as port:
        async with connect(f"ws://127.0.0.1:{port}/v1/session", proxy=None) as ws:
            async def send(kind, **data):
                await ws.send(json.dumps({"type": kind, "data": data}))

            async def event(name):
                while True:
                    raw = await ws.recv()
                    if isinstance(raw, bytes):
                        continue
                    item = json.loads(raw)
                    result["events"].append(item["type"])
                    if item["type"] == name:
                        return item["data"]

            await send("session.create", owner_nonce=nonce, owner_proof=owner_proof(token, OWNER_APP_ROLE, nonce),
                       mode="dry-run", platform="windows")
            created = await event("session.created")
            assert created["owner_proof"] == owner_proof(token, OWNER_BRAIN_ROLE, nonce)
            ready = await event("runtime.ready")
            assert ready["control"]["origin"] == created["session"]
            client = TaskControlClient(**ready["control"], timeout_s=3)
            assert (await client.status())["capabilities"]["bound_ptt_v1"]
            await send("input.takeover", task_id="expired", revision=1, session_generation=1, reason="click")
            await send("input.task.enqueue", command_id="a", text="整理销售表", mode="dry-run",
                       scope="", replay=False)
            while not (await client.status()).get("task"):
                await asyncio.sleep(.02)
            await send("input.turn.begin", utterance_id="u1", command_id="v.1", source="ptt",
                       intent="revise", task_id="t1", session_generation=1, revision=0,
                       mode="dry-run", scope="", draft=False, audio_seq_begin=1)
            hold = await event("turn.hold")
            assert hold["dispatch_blocked"]
            assert (await client.status("t1"))["task"]["dispatch_blocked"]
            await ws.send(HEADER.pack(2, 0., 1) + b"\x10\x23" * 2400)
            await send("input.turn.end", utterance_id="u1")
            answer = await event("turn.transcript")
            assert answer.get("outcome") == "submitted", answer.get("outcome")
            assert (await client.status("t1"))["task"]["revision"] == 1
            await send("input.turn.end", utterance_id="u1")
            await send("input.takeover", task_id="t1", revision=1, session_generation=1, reason="click")
            while "user_takeover" not in (await client.status("t1"))["task"]["pause_reasons"]:
                await asyncio.sleep(.02)
            result.update(cross_process=True, stale_takeover_connection_survived=True,
                          owner=True, command_count=1, revision=1, takeover=True,
                          dispatch_blocked=(await client.status("t1"))["task"]["dispatch_blocked"])
            assert result["dispatch_blocked"]


async def main(out):
    result = dict(events=[], passed=False, native_host=False, microphone=False, asr="fixture", model="memory")
    os.environ.update(FREEFALL_PLANNER_BACKEND="opencode", FREEFALL_COMPUTER_USE="structured")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["FREEFALL_DATA_DIR"] = tmp
        try:
            await asyncio.wait_for(exercise(result), 25)
            result["passed"] = True
        finally:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(result, indent=2), encoding="utf8")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("requires assertions")
    asyncio.run(main(Path(sys.argv[1])))
