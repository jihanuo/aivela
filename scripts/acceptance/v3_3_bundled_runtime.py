"""Offline, authenticated runtime boot with the unpacked Python and OpenCode.
A noncredential placeholder exercises config validation. No task or model request.
"""

import asyncio
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

from websockets.asyncio.client import connect

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from freefall.server import owner_proof, OWNER_APP_ROLE, OWNER_BRAIN_ROLE
from aivela.integration.task_control import TaskControlClient


def spawn(package, root):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    token = secrets.token_hex(32)
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() in {"SYSTEMROOT", "PATH", "WINDIR", "COMSPEC", "TEMP", "TMP", "PATHEXT"}
    }
    env.update(
        APPDATA=str(root),
        LOCALAPPDATA=str(root),
        USERPROFILE=str(root),
        FREEFALL_RUNTIME_HOOK="aivela.integration.production:hook",
        FREEFALL_EXIT_WITH_APP="1",
        FREEFALL_OWNER_TOKEN=token,
        FREEFALL_DATA_DIR=str(root / "data"),
        FREEFALL_PLANNER_BACKEND="opencode",
        FREEFALL_DESKTOP_STATE="1",
        FREEFALL_TASK_CONTROL="1",
        FREEFALL_COMPUTER_USE="structured",
        FREEFALL_OPENCODE_BIN=str(package / "resources/opencode.exe"),
        FREEFALL_APP_KEYS="DEEPSEEK_API_KEY",
        DEEPSEEK_API_KEY="offline-fixture-not-a-credential",
    )
    with (root / "run.log").open("wb") as log:
        proc = subprocess.Popen(
            [
                package / "brain/python/python.exe",
                "-I",
                "-B",
                "-u",
                "-m",
                "freefall.cli",
                "serve",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--only-named-hosted",
                "--decider",
                "local",
                "--app-provider",
                "deepseek:deepseek-flash",
                "--stt",
                "off",
            ],
            env=env,
            cwd=root,
            stdin=subprocess.PIPE,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    return proc, port, token


async def listen(proc, port):
    while True:
        if proc.poll() is not None:
            raise RuntimeError(f"early exit {proc.returncode}")
        try:
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.close()
            await w.wait_closed()
            break
        except OSError:
            await asyncio.sleep(0.2)


async def stop(proc):
    proc.stdin.close()
    try:
        return await asyncio.to_thread(proc.wait, 12)
    except subprocess.TimeoutExpired:
        proc.terminate()
        proc.wait(5)
        raise


async def run(package, root, result):
    started = time.monotonic()
    nonce = secrets.token_hex(16)
    proc, port, token = spawn(package, root)
    try:
        async with asyncio.timeout(60):
            await listen(proc, port)
            async with connect(f"ws://127.0.0.1:{port}/v1/session", proxy=None) as ws:
                await ws.send(
                    json.dumps(
                        {
                            "type": "session.create",
                            "data": {
                                "owner_nonce": nonce,
                                "owner_proof": owner_proof(token, OWNER_APP_ROLE, nonce),
                                "mode": "dry-run",
                                "platform": "windows",
                            },
                        }
                    )
                )
                session = None
                async for raw in ws:
                    event = json.loads(raw)
                    data = event["data"]
                    if event["type"] == "session.created":
                        assert data["owner_proof"] == owner_proof(token, OWNER_BRAIN_ROLE, nonce)
                        session = data["session"]
                        result["owner_verified"] = True
                    if event["type"] == "runtime.stopped":
                        raise RuntimeError(
                            data["reason"]
                            .replace(token, "[hidden]")
                            .replace("offline-fixture-not-a-credential", "[hidden]")[:180]
                        )
                    if event["type"] == "runtime.ready":
                        endpoint = data["control"]
                        assert session and endpoint["origin"] == session and endpoint["host"] == "127.0.0.1"
                        client = TaskControlClient(**endpoint, timeout_s=4)
                        await client.health()
                        status = await client.status()
                        assert status["capabilities"]["explicit_enqueue_v1"] and not status["queue"]
                        result.update(
                            ready_ms=round(1000 * (time.monotonic() - started)), control="ok", model_requests=0
                        )
                        return
                raise RuntimeError("unexpected close")
    finally:
        result["exit"] = await stop(proc)


if __name__ == "__main__":
    result = {}
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            asyncio.run(run(Path(sys.argv[1]).resolve(), Path(tmp), result))
    finally:
        Path(sys.argv[2]).write_text(json.dumps(result, indent=2), encoding="utf8")
        print(result)
