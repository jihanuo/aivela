"""Check only the caller's loopback sockets and a temporary, owned OpenCode child.

Run with a development Python that has the project's test dependencies.
Never changes network settings, sends model prompts or prints the child token.
"""
import argparse
import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from aivela.runtime.opencode.server import OpenCodeServer, ServerConfig

SELF_CONNECT = """
import socket
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    listener.settimeout(2)
    try:
        with socket.create_connection(listener.getsockname(), 2):
            sock, _ = listener.accept()
            sock.close()
            print("connected")
    except OSError as exc:
        print(type(exc).__name__)
"""


async def check(package):
    result = {}
    for name, python in (("system_python", sys.executable),
                         ("portable_python", package / "brain/python/python.exe")):
        result[name] = subprocess.check_output(
            [python, "-I", "-B", "-c", SELF_CONNECT], text=True, timeout=15
        ).strip()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        server = OpenCodeServer(ServerConfig(
            executable=str(package / "resources/opencode.exe"), workdir=root / "work",
            config_dir=root / "config", data_dir=root / "data", startup_timeout_s=10,
        ))
        task = asyncio.create_task(server.start())
        try:
            for _ in range(40):
                await asyncio.sleep(0.25)
                if task.done() or "listening" in server.log_tail():
                    break
            result["opencode_log_listening"] = "listening" in server.log_tail()
            if server.proc and server.port:
                sockets = subprocess.check_output(["netstat", "-anop", "tcp"], timeout=10)
                result["pid_listening"] = any(
                    str(server.proc.pid) == line.split()[-1] and
                    f"127.0.0.1:{server.port} " in line and "LISTENING" in line
                    for line in sockets.decode("ascii", "ignore").splitlines() if line.strip()
                )
                try:
                    _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", server.port), 3)
                    writer.close()
                    await writer.wait_closed()
                    result["system_python_to_opencode"] = "connected"
                except OSError as exc:
                    result["system_python_to_opencode"] = type(exc).__name__
            try:
                await asyncio.wait_for(asyncio.shield(task), 8)
                result["opencode_health"] = "ok"
            except Exception as exc:
                result["opencode_health"] = type(exc).__name__
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await server.stop()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--package", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    data = asyncio.run(check(args.package.resolve(strict=True)))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(data, indent=2), encoding="utf8")
    print(data)
    raise SystemExit(int(data["opencode_health"] != "ok" or
                         any(data.get(k) != "connected" for k in
                             ("system_python", "portable_python", "system_python_to_opencode"))))
