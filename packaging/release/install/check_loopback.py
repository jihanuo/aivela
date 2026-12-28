"""Read-only health check for the extracted Aivela package on Windows.

No credentials, prompts, model requests, policy changes or LAN listeners.
"""

import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

from aivela.runtime.opencode.server import OpenCodeServer, OpenCodeServerError, ServerConfig
from aivela.runtime.opencode.client import OpenCodeClient, OPENCODE_VERSION


def check_python():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(3)
        with socket.create_connection(listener.getsockname(), 3) as client:
            with listener.accept()[0] as peer:
                peer.settimeout(3)
                probe = os.urandom(12)
                client.sendall(probe)
                with peer.makefile("rb") as stream:
                    if stream.read(len(probe)) != probe:
                        raise ConnectionError("unexpected local response")


async def check_engine(exe):
    with tempfile.TemporaryDirectory(prefix="aivela-check-", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        cfg = ServerConfig(
            executable=str(exe),
            workdir=root / "work",
            config_dir=root / "config",
            data_dir=root / "data",
            startup_timeout_s=20,
        )
        server = OpenCodeServer(cfg)
        try:
            info = await server.start()
            if info.version != OPENCODE_VERSION:
                return "version_mismatch"
            async with OpenCodeClient(server.base_url, server.password, timeout_s=4) as client:
                client.check_version(await client.health())
            return "ok"
        except OpenCodeServerError:
            if "listening" in server.log_tail().lower():
                return "listening_but_unreachable"
            return "startup_failed"
        except Exception as exc:
            return type(exc).__name__
        finally:
            await server.stop()


def check_event_loop():
    # Never let a policy change between the TCP probe and socketpair creation
    # hang the diagnostic itself. This child never starts the model service.
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-c", "import asyncio; asyncio.run(asyncio.sleep(0))"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=6, check=False,
        )
        return "ok" if not proc.returncode else "initialization_failed"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return type(exc).__name__


def main():
    started = time.monotonic()
    result = {"brain/python/python.exe": "not_tested", "asyncio": "not_tested",
              "resources/opencode.exe": "not_tested"}
    try:
        check_python()
        result["brain/python/python.exe"] = "ok"
    except OSError as exc:
        result["brain/python/python.exe"] = type(exc).__name__
    exe = Path(__file__).resolve().parent / "resources/opencode.exe"
    # Windows asyncio creates its own socket pair. Do not even construct
    # the event loop when local accepts are filtered: it may block in init.
    if result["brain/python/python.exe"] == "ok":
        result["asyncio"] = check_event_loop()
    if result["asyncio"] == "ok":
        result["resources/opencode.exe"] = asyncio.run(check_engine(exe)) if exe.is_file() else "missing"
    if "--json" in sys.argv:
        print(json.dumps({"checks": result, "elapsed_ms": round((time.monotonic() - started) * 1000)}))
        return int(any(value != "ok" for value in result.values()))
    print(json.dumps(result, indent=2))
    if any(value != "ok" for value in result.values()):
        print("Local startup failed. First failed stage:", next(k for k, v in result.items() if v != "ok"))
        print("Timeout or listening_but_unreachable: ask your administrator to check TCP loopback")
        print("for the listed programs (source AND destination 127.0.0.1 only).")
        print("Do not open LAN ports or disable the firewall.")
        return 1
    print("Local Python and OpenCode are reachable. No model or user settings were tested.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
