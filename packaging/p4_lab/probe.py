"""probe: start the *stage's own* programs, isolated, on 127.0.0.1 dynamic ports
and record what each layer really did. Standard library only.

    python run.py probe --stage STAGE --case local-only --out OUT
                        [--stage-diff stage-diff.json | --allow-unverified]
                        [--work-root C:\\somewhere-on-C] [--timeout 20] [--keep-work]

Layers, each with its own child, port, timeout and result; "connect" (TCP
established) and "handshake" (the application answered correctly) are separate
columns:
  python_socket   stage brain\\python\\python.exe self-connect + echo
  python_asyncio  same interpreter: asyncio TCP server/client pair
  websocket       same interpreter with its bundled websockets: RFC 6455
                  handshake (101 + accept key) and echo, client side stdlib
  opencode        resources\\opencode.exe serve: /global/health version gate,
                  empty session, stop, no residual process or listener
  host_protocol   brain (freefall.cli serve + Aivela production hook) spoken to
                  by a host-side client: owner HMAC proof in session.created,
                  runtime.ready control endpoint health/status, clean exit
  native_host_launch  NOT run: Aivela.exe opens a visible window and WebView2

Isolation: a private root on the drive of ``--work-root`` (default %TEMP%)
holds work / config / data / logs / a private profile (APPDATA, LOCALAPPDATA,
USERPROFILE, HOME, XDG_*). The real %APPDATA%\\Aivela and %LOCALAPPDATA%\\Aivela
are never read or written: the child environment is an allowlist plus these
overrides, never a copy of the parent's. Every long-running child goes into a
Job object with KILL_ON_JOB_CLOSE. Only PIDs this probe started are stopped.

Output: ``probe.json``. Exit: 0 every step ran and passed, 1 a step failed,
2 blocked / not run (a skipped real launch is never a pass).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import os
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

try:
    from . import _p4lab as L
except ImportError:  # run as a script: python packaging/p4_lab/run.py
    import _p4lab as L

CASES = ("local-only",)
PINNED_OPENCODE = "1.19.6"  # aivela.runtime.opencode.client.OPENCODE_VERSION
OWNER_APP_ROLE = b"freefall owner app\n"    # freefall.server.OWNER_APP_ROLE
OWNER_BRAIN_ROLE = b"freefall owner brain\n"  # freefall.server.OWNER_BRAIN_ROLE
# A non-credential placeholder, exactly what the R1 bundled-runtime check used.
PLACEHOLDER_KEY = "offline-fixture-not-a-credential"
PARENT_ALLOWLIST = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "LANG", "LC_ALL", "TERM")

SOCKET_CODE = r'''
import json, os, socket, sys
timeout = float(sys.argv[1])
out = {"connect": "not_started", "echo": "not_started", "bound": None}
try:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(timeout)
        out["bound"] = list(listener.getsockname())
        try:
            with socket.create_connection(listener.getsockname(), timeout) as client:
                out["connect"] = "ok"
                with listener.accept()[0] as peer:
                    peer.settimeout(timeout)
                    probe = os.urandom(12)
                    client.sendall(probe)
                    with peer.makefile("rb") as stream:
                        out["echo"] = "ok" if stream.read(len(probe)) == probe else "mismatch"
        except OSError as exc:
            out["connect"] = type(exc).__name__
except OSError as exc:
    out["bind"] = type(exc).__name__
print(json.dumps(out))
'''

ASYNCIO_CODE = r'''
import asyncio, json, sys
timeout = float(sys.argv[1])
PAYLOAD = b"p4lab-asyncio-echo!"
async def echo(reader, writer):
    try:
        data = await asyncio.wait_for(reader.readexactly(len(PAYLOAD)), timeout)
        writer.write(data)
        await writer.drain()
        await asyncio.wait_for(reader.read(), timeout)  # the client closes first: no reset with unread data
    finally:
        writer.close()
async def main():
    out = {"init": "ok", "bound": None, "connect": "not_started", "echo": "not_started"}
    server = await asyncio.start_server(echo, "127.0.0.1", 0)
    out["bound"] = list(server.sockets[0].getsockname())
    port = out["bound"][1]
    async def client():
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        out["connect"] = "ok"
        writer.write(PAYLOAD)
        await writer.drain()
        data = await asyncio.wait_for(reader.readexactly(len(PAYLOAD)), timeout)
        out["echo"] = "ok" if data == PAYLOAD else "mismatch"
        writer.close()
    try:
        await asyncio.wait_for(client(), timeout)
    except Exception as exc:
        out["error"] = type(exc).__name__
    finally:
        server.close()
        await server.wait_closed()
    print(json.dumps(out))
asyncio.run(main())
'''


class ProbeError(RuntimeError):
    pass


# ---------------------------------------------------------------- isolation
class PrivateRoot:
    """Private directories for everything the children touch."""

    def __init__(self, base: Path | None):
        self.root = Path(tempfile.mkdtemp(prefix="aivela-p4lab-", dir=str(base) if base else None))
        self.profile = self.root / "profile"
        for sub in ("work", "config", "data", "logs", "tmp", "opencode/config", "opencode/data",
                    "profile/AppData/Roaming/Aivela", "profile/AppData/Local/Aivela", "config/freefall"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        self.data_dir = self.root / "data"

    def env(self, extra: dict[str, str]) -> dict[str, str]:
        profile = self.profile
        env = {name: os.environ[name] for name in PARENT_ALLOWLIST if name in os.environ}
        env.update({
            "TEMP": str(self.root / "tmp"), "TMP": str(self.root / "tmp"),
            "USERPROFILE": str(profile), "HOME": str(profile),
            "HOMEDRIVE": profile.drive, "HOMEPATH": str(profile)[len(profile.drive):],
            "APPDATA": str(profile / "AppData" / "Roaming"), "LOCALAPPDATA": str(profile / "AppData" / "Local"),
            "XDG_CONFIG_HOME": str(self.root / "config" / "xdg-config"), "XDG_DATA_HOME": str(self.root / "data" / "xdg-data"),
            "XDG_STATE_HOME": str(self.root / "data" / "xdg-state"), "XDG_CACHE_HOME": str(self.root / "data" / "xdg-cache"),
        })
        env.update(extra)
        return env

    def opencode_env(self, password: str) -> dict[str, str]:
        data = self.root / "opencode" / "data"
        return self.env({
            "OPENCODE_SERVER_PASSWORD": password,
            "OPENCODE_CONFIG_DIR": str(self.root / "opencode" / "config"),
            "OPENCODE_DATA_DIR": str(data),
            "XDG_CONFIG_HOME": str(data / "xdg-config"), "XDG_DATA_HOME": str(data / "xdg-data"),
            "XDG_STATE_HOME": str(data / "xdg-state"), "XDG_CACHE_HOME": str(data / "xdg-cache"),
            "OPENCODE_DISABLE_AUTOUPDATE": "1", "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
            "OPENCODE_DISABLE_CLAUDE_CODE": "1", "OPENCODE_DISABLE_EXTERNAL_SKILLS": "1",
        })

    def brain_env(self, token: str, stage: Path) -> dict[str, str]:
        # Mirrors clients/windows-app/src/brain.rs command() and the R1 bundled-runtime check.
        return self.env({
            "FREEFALL_RUNTIME_HOOK": "aivela.integration.production:hook",
            "FREEFALL_EXIT_WITH_APP": "1",
            "FREEFALL_OWNER_TOKEN": token,
            "FREEFALL_DATA_DIR": str(self.root / "data" / "freefall"),
            "FREEFALL_PLANNER_BACKEND": "opencode",
            "FREEFALL_OPENCODE_BIN": str(stage / "resources" / "opencode.exe"),
            "FREEFALL_DESKTOP_STATE": "1",
            "FREEFALL_TASK_CONTROL": "1",
            "FREEFALL_APP_KEYS": "DEEPSEEK_API_KEY",
            "DEEPSEEK_API_KEY": PLACEHOLDER_KEY,
            "AIVELA_DESKTOP_PREFLIGHT": "1",
            "AIVELA_VISUAL_FALLBACK": "0", "AIVELA_OMNIPARSER_V3": "0",
            "AIVELA_BROWSER_AUTHORIZED_DOMAINS": "", "AIVELA_PARALLEL_SCHEDULING": "0",
        })

    def cleanup(self) -> dict:
        try:
            shutil.rmtree(self.root)
        except OSError as exc:
            return {"removed": False, "error": L.scrub(str(exc))}
        return {"removed": not self.root.exists()}

    def describe(self) -> dict:
        return {"root": self.root, "drive": self.root.drive, "overrides": sorted(
            ["TEMP", "TMP", "USERPROFILE", "HOME", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
             "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"]),
            "parent_allowlist": list(PARENT_ALLOWLIST)}


def spawn(argv: list[str], *, env: dict, cwd: Path, log: Path, stdin: bool = False) -> subprocess.Popen:
    handle = log.open("ab")
    proc = subprocess.Popen(
        argv, env=env, cwd=str(cwd), stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
        stdout=handle, stderr=subprocess.STDOUT, creationflags=L.CREATE_NO_WINDOW)
    proc._p4lab_log = handle  # type: ignore[attr-defined]
    return proc


def close_log(proc: subprocess.Popen) -> None:
    handle = getattr(proc, "_p4lab_log", None)
    if handle is not None and not handle.closed:
        handle.close()


def tail(log: Path, limit: int = 1500) -> str:
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return L.scrub(text[-limit:])


def wait_tcp(port: int, deadline_s: float, proc: subprocess.Popen | None = None) -> tuple[bool, float, str]:
    """Poll a TCP connect; stop on deadline or when the child is gone."""
    started = time.monotonic()
    last = ""
    while time.monotonic() - started < deadline_s:
        if proc is not None and proc.poll() is not None:
            return False, time.monotonic() - started, f"child exited with code {proc.returncode}"
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                return True, time.monotonic() - started, last
        except OSError as exc:
            last = type(exc).__name__
            time.sleep(0.25)
    return False, time.monotonic() - started, last or "TimeoutError"


def listeners_of(pid: int) -> list[dict]:
    return [item for item in L.netstat_listeners() if item["pid"] == pid]


def unexpected_listeners(pid: int, expected_ports: set[int]) -> list[dict]:
    """Listeners owned by ``pid`` that are not loopback-only on an expected port."""
    bad = []
    for item in listeners_of(pid):
        if item["host"] != "127.0.0.1" or item["port"] not in expected_ports:
            bad.append(item)
    return bad


def stop(proc: subprocess.Popen, job: L._KillJob | None, *, stdin_close: bool = False, grace: float = 10.0) -> dict:
    """Stop only this child: stdin close (brain), terminate, kill; then wait."""
    if stdin_close and proc.stdin is not None:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
    forced = False
    if proc.poll() is None:
        forced = True
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
    if job is not None:
        job.close()
    close_log(proc)
    return {"exit_code": proc.returncode, "forced": forced, "alive_after": proc.poll() is None}


# ---------------------------------------------------------------- websocket client (RFC 6455)
class WebSocketClient:
    def __init__(self, host: str, port: int, path: str, timeout: float = 5.0):
        self.host, self.port, self.path, self.timeout = host, port, path, timeout
        self.sock: socket.socket | None = None
        self.accepted = False

    def connect(self) -> float:
        started = time.monotonic()
        self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        key = base64.b64encode(secrets.token_bytes(16)).decode()
        request = (f"GET {self.path} HTTP/1.1\r\nHost: {self.host}:{self.port}\r\nUpgrade: websocket\r\n"
                   f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(request.encode())
        raw = b""
        while b"\r\n\r\n" not in raw:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("closed during handshake")
            raw += chunk
        head, _, rest = raw.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        if " 101 " not in lines[0] + " ":
            raise ConnectionError(f"upgrade refused: {lines[0]}")
        headers = {}
        for line in lines[1:]:
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        expected = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        if headers.get("sec-websocket-accept") != expected:
            raise ConnectionError("bad Sec-WebSocket-Accept")
        self.accepted = True
        self.buffer = rest
        return time.monotonic() - started

    def _read(self, n: int) -> bytes:
        while len(self.buffer) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("closed")
            self.buffer += chunk
        data, self.buffer = self.buffer[:n], self.buffer[n:]
        return data

    def send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        header = bytes([0x81])
        mask = secrets.token_bytes(4)
        if len(payload) < 126:
            header += bytes([0x80 | len(payload)])
        elif len(payload) < 65536:
            header += bytes([0x80 | 126]) + struct.pack("!H", len(payload))
        else:
            header += bytes([0x80 | 127]) + struct.pack("!Q", len(payload))
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def recv_text(self, timeout: float) -> str:
        self.sock.settimeout(timeout)
        while True:
            first, second = self._read(2)
            opcode = first & 0x0F
            length = second & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read(8))[0]
            mask = self._read(4) if second & 0x80 else b""
            payload = self._read(length)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x1:
                return payload.decode("utf-8")
            if opcode == 0x8:
                raise ConnectionError("closed by peer")
            if opcode == 0x9:  # ping -> pong
                self.sock.sendall(bytes([0x8A, 0x80]) + b"\0\0\0\0")

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.sendall(bytes([0x88, 0x80]) + b"\0\0\0\0")
                self.sock.close()
            except OSError:
                pass
            self.sock = None


# ---------------------------------------------------------------- steps
def step(name: str, **fields: Any) -> dict:
    base = {"step": name, "result": "unknown", "connect": "not_run", "handshake": "not_run",
            "listener_pid": None, "address": None, "elapsed_ms": 0, "detail": {}}
    base.update(fields)
    return base


def probe_python_socket(python: Path, root: PrivateRoot, timeout: float) -> dict:
    record = step("python_socket", executable=python)
    started = time.monotonic()
    proc = subprocess.Popen([str(python), "-I", "-B", "-c", SOCKET_CODE, str(timeout)], env=root.env({}), cwd=str(root.root / "work"),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=L.CREATE_NO_WINDOW)
    record["listener_pid"] = proc.pid
    try:
        out, _err = proc.communicate(timeout=timeout + 10)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.communicate()
        record.update(result="timeout", detail={"status": "child did not finish", "stderr": L.scrub((exc.stderr or b"").decode('utf-8', 'replace')[-500:])})
        record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        return record
    record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    record["exit_code"] = proc.returncode
    try:
        parsed = json.loads(out.decode("utf-8", "replace").strip().splitlines()[-1])
    except (ValueError, IndexError):
        parsed = {}
        record["detail"]["stderr"] = L.scrub(_err.decode("utf-8", "replace")[-500:])
    record["detail"] = {**record["detail"], **parsed}
    record["address"] = f"127.0.0.1:{parsed['bound'][1]}" if isinstance(parsed.get("bound"), list) else None
    record["connect"] = "ok" if parsed.get("connect") == "ok" else ("failed" if parsed.get("connect") else "unknown")
    record["handshake"] = "ok" if parsed.get("echo") == "ok" else ("failed" if parsed.get("echo") else "not_run")
    record["result"] = "ok" if record["connect"] == "ok" and record["handshake"] == "ok" else "failed"
    return record


def probe_python_asyncio(python: Path, root: PrivateRoot, timeout: float) -> dict:
    record = step("python_asyncio", executable=python)
    started = time.monotonic()
    proc = subprocess.Popen([str(python), "-I", "-B", "-c", ASYNCIO_CODE, str(timeout)], env=root.env({}), cwd=str(root.root / "work"),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=L.CREATE_NO_WINDOW)
    record["listener_pid"] = proc.pid
    try:
        out, _err = proc.communicate(timeout=timeout + 10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        record.update(result="timeout", detail={"status": "child did not finish (event loop init may be blocked)"})
        record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        return record
    record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    record["exit_code"] = proc.returncode
    try:
        parsed = json.loads(out.decode("utf-8", "replace").strip().splitlines()[-1])
    except (ValueError, IndexError):
        parsed = {}
        record["detail"]["stderr"] = L.scrub(_err.decode("utf-8", "replace")[-500:])
    record["detail"].update(parsed)
    record["address"] = f"127.0.0.1:{parsed['bound'][1]}" if isinstance(parsed.get("bound"), list) else None
    # init: the event loop and its socket pair came up (what check_loopback.py tests);
    # connect/handshake: a TCP server/client pair inside that loop exchanged the payload.
    record["detail"]["event_loop_init"] = parsed.get("init", "failed") if parsed else "failed"
    record["connect"] = "ok" if parsed.get("connect") == "ok" else ("failed" if parsed else "not_run")
    record["handshake"] = "ok" if parsed.get("echo") == "ok" else ("failed" if parsed.get("echo") else "not_run")
    record["result"] = "ok" if record["connect"] == "ok" and record["handshake"] == "ok" else "failed"
    return record


def probe_websocket(python: Path, root: PrivateRoot, timeout: float, job: L._KillJob) -> dict:
    record = step("python_websocket", executable=python)
    ready = root.root / "ws-ready.json"
    log = root.root / "logs" / "ws-server.log"
    proc = spawn([str(python), "-I", "-B", str(L.LAB_DIR / "_ws_echo_server.py"), str(ready), str(timeout + 30)], env=root.env({}),
                 cwd=root.root / "work", log=log, stdin=True)
    job.assign(proc)
    record["listener_pid"] = proc.pid
    started = time.monotonic()
    try:
        deadline = time.monotonic() + timeout
        while not ready.exists() and time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.1)
        if not ready.exists():
            record.update(result="failed" if proc.poll() is not None else "timeout",
                          detail={"status": "server not ready", "exit_code": proc.returncode, "log": tail(log)})
            return record
        info = json.loads(ready.read_text(encoding="utf-8"))
        record["address"] = f"{info['host']}:{info['port']}"
        record["detail"]["bound"] = [info["host"], info["port"]]
        client = WebSocketClient("127.0.0.1", info["port"], "/")
        try:
            record["elapsed_ms"] = round(client.connect() * 1000)
            record["connect"] = "ok"
            record["handshake"] = "ok"
        except (OSError, ConnectionError) as exc:
            record["connect"] = "failed" if not client.accepted else "ok"
            record["handshake"] = "failed"
            record["detail"]["error"] = type(exc).__name__ + ": " + L.scrub(str(exc))[:200]
            record["result"] = "failed"
            return record
        payload = "p4lab-" + secrets.token_hex(8)
        client.send_text(payload)
        echoed = client.recv_text(timeout)
        record["handshake"] = "ok" if echoed == payload else "failed"
        client.close()
        bad = unexpected_listeners(proc.pid, {info["port"]})
        record["detail"]["unexpected_listeners"] = bad
        record["result"] = "ok" if echoed == payload and not bad else "failed"
        return record
    finally:
        record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        record["stop"] = stop(proc, job, stdin_close=True)
        record["result"] = "failed" if record["stop"]["alive_after"] else record["result"]


def http_call(port: int, method: str, path: str, password: str, body: dict | None = None, timeout: float = 5.0) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    headers = {"Authorization": "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode(), "Accept": "application/json"}
    payload = json.dumps(body).encode() if body is not None else None
    try:
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        try:
            return response.status, json.loads(raw) if raw else None
        except ValueError:
            return response.status, raw[:200].decode("utf-8", "replace")
    finally:
        conn.close()


def probe_opencode(exe: Path, root: PrivateRoot, timeout: float, job: L._KillJob, pinned: str) -> dict:
    record = step("opencode", executable=exe)
    port = L.free_port()
    password = secrets.token_urlsafe(32)
    log = root.root / "logs" / "opencode.log"
    proc = spawn([str(exe), "serve", "--hostname", "127.0.0.1", "--port", str(port), "--pure"], env=root.opencode_env(password),
                 cwd=root.root / "work", log=log)
    job.assign(proc)
    record["listener_pid"] = proc.pid
    record["address"] = f"127.0.0.1:{port}"
    started = time.monotonic()
    try:
        connected, waited, why = wait_tcp(port, timeout, proc)
        record["detail"]["tcp_wait_ms"] = round(waited * 1000)
        record["connect"] = "ok" if connected else ("failed" if proc.poll() is not None else "timeout")
        record["detail"]["tcp_note"] = why
        if connected:
            bad = unexpected_listeners(proc.pid, {port})
            record["detail"]["unexpected_listeners"] = bad
            session = None
            try:
                status, health = http_call(port, "GET", "/global/health", password, timeout=5)
                record["detail"]["health_http"] = status
                version = health.get("version") if isinstance(health, dict) else None
                record["detail"]["version"] = version
                if status == 200 and isinstance(health, dict) and health.get("healthy") is True:
                    record["handshake"] = "ok"
                    status, created = http_call(port, "POST", "/api/session", password, {"title": "p4 lab probe"})
                    session = (created or {}).get("data", {}).get("id") if isinstance(created, dict) else None
                    record["detail"]["session_created"] = bool(session and session.startswith("ses_"))
                    if record["detail"]["session_created"]:
                        status, messages = http_call(port, "GET", f"/session/{session}/message", password)
                        record["detail"]["empty_session"] = messages == []
                        status, busy = http_call(port, "GET", "/session/status", password)
                        record["detail"]["status_busy_count"] = len(busy) if isinstance(busy, dict) else None
                        http_call(port, "DELETE", f"/api/session/{session}", password)
                else:
                    record["handshake"] = "failed"
            except (OSError, http.client.HTTPException) as exc:
                record["handshake"] = "failed"
                record["detail"]["error"] = type(exc).__name__
            record["result"] = "ok" if (record["handshake"] == "ok" and record["detail"].get("session_created")
                                        and record["detail"].get("empty_session") and version == pinned and not bad) else "failed"
            if record["result"] != "ok" and record["handshake"] == "ok":
                record["detail"]["failure"] = "health ok but version, session or listener check failed"
        else:
            record["result"] = "failed" if proc.poll() is not None else "timeout"
            if proc.poll() is None and "listening" in tail(log).lower():
                record["detail"]["note"] = "listening_but_unreachable (as in check_loopback.py)"
        return record
    finally:
        record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        record["stop"] = stop(proc, job)
        record["log_tail"] = tail(log, 600)
        if record["stop"]["alive_after"]:
            record["result"] = "failed"


def probe_host_protocol(python: Path, stage: Path, root: PrivateRoot, timeout: float, job: L._KillJob) -> dict:
    record = step("host_protocol", executable=python, client="simulated host (stdlib WebSocket + HMAC), real Aivela.exe not launched")
    port = L.free_port()
    token = secrets.token_hex(32)
    log = root.root / "logs" / "brain.log"
    config = root.root / "config" / "freefall" / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    # The brain refuses a missing --config file; an empty one means "no user settings".
    config.write_text("# p4 lab probe: no user settings, no model credential\n", encoding="utf-8")
    argv = [str(python), "-I", "-B", "-u", "-m", "freefall.cli", "serve", "--host", "127.0.0.1", "--port", str(port),
            "--only-named-hosted", "--decider", "local", "--app-provider", "deepseek:deepseek-flash", "--stt", "off", "--config", str(config)]
    proc = spawn(argv, env=root.brain_env(token, stage), cwd=root.root / "work", log=log, stdin=True)
    job.assign(proc)
    record["listener_pid"] = proc.pid
    record["address"] = f"127.0.0.1:{port}"
    started = time.monotonic()
    ws = None
    try:
        connected, waited, why = wait_tcp(port, timeout, proc)
        record["detail"]["tcp_wait_ms"] = round(waited * 1000)
        record["connect"] = "ok" if connected else ("failed" if proc.poll() is not None else "timeout")
        record["detail"]["tcp_note"] = why
        if not connected:
            record["result"] = "failed" if proc.poll() is not None else "timeout"
            return record
        ws = WebSocketClient("127.0.0.1", port, "/v1/session", timeout=min(timeout, 10))
        ws.connect()
        nonce = secrets.token_hex(16)
        ws.send_text(json.dumps({"type": "session.create", "data": {
            "owner_nonce": nonce, "owner_proof": hmac.new(token.encode(), OWNER_APP_ROLE + nonce.encode(), hashlib.sha256).hexdigest(),
            "mode": "dry-run", "platform": "windows"}}))
        expected_brain = hmac.new(token.encode(), OWNER_BRAIN_ROLE + nonce.encode(), hashlib.sha256).hexdigest()
        deadline = time.monotonic() + timeout
        control = None
        while time.monotonic() < deadline:
            event = json.loads(ws.recv_text(max(1.0, deadline - time.monotonic())))
            kind = event.get("type")
            data = event.get("data") or {}
            if kind == "session.created":
                record["detail"]["owner_proof_verified"] = data.get("owner_proof") == expected_brain
                record["handshake"] = "ok" if record["detail"]["owner_proof_verified"] else "failed"
                if record["handshake"] == "failed":
                    record["result"] = "failed"
                    return record
            elif kind == "runtime.ready":
                control = data.get("control")
                record["detail"]["backend"] = data.get("backend")
                record["detail"]["capabilities_keys"] = sorted((data.get("capabilities") or {}).keys())[:20]
                break
            elif kind == "runtime.stopped":
                record["detail"]["stopped_reason"] = L.scrub(str(data.get("reason", ""))[:200]).replace(PLACEHOLDER_KEY, "<placeholder>")
                record["result"] = "failed"
                return record
        if control is None:
            record["result"] = "timeout" if record["handshake"] == "ok" else "failed"
            record["detail"]["failure"] = "runtime.ready not received"
            return record
        record["detail"]["control"] = {k: control.get(k) for k in ("host", "port", "origin")}
        record["detail"]["control"]["bound"] = [i for i in listeners_of(proc.pid) if i["port"] == control.get("port")]
        # Control channel: one JSON line per call, token required.
        control_ok = {}
        for op in ("health", "status"):
            with socket.create_connection((control["host"], int(control["port"])), timeout=5) as sock:
                sock.sendall((json.dumps({"op": op, "origin": control["origin"], "token": control["token"]}) + "\n").encode())
                sock.settimeout(5)
                line = b""
                while not line.endswith(b"\n"):
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    line += chunk
                answer = json.loads(line)
                control_ok[op] = {"ok": bool(answer.get("ok")), "value": answer.get("value") if op == "status" else None}
        record["detail"]["control_calls"] = control_ok
        # The brain may listen on: the WebSocket port we chose, the task-control port
        # announced in runtime.ready, and its documented control channel
        # (~/.freefall/control-<ws port>.json in the private profile names the port;
        # the token inside is never recorded). Anything else is flagged.
        documented = set()
        for path in (root.profile / ".freefall").glob("control-*.json"):
            try:
                documented.add(int(json.loads(path.read_text(encoding="utf-8"))["port"]))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        expected_ports = {port, int(control["port"])} | documented
        bad = unexpected_listeners(proc.pid, expected_ports)
        record["detail"]["unexpected_listeners"] = bad
        extra = [i for i in listeners_of(proc.pid) if i["port"] not in {port, int(control["port"])}]
        record["detail"]["extra_loopback_listeners"] = extra
        record["detail"]["documented_control_channels"] = sorted(documented)
        status_value = control_ok["status"]["value"] or {}
        record["result"] = "ok" if (all(v["ok"] for v in control_ok.values()) and not status_value.get("queue") and not bad) else "failed"
        return record
    except (OSError, ConnectionError, ValueError) as exc:
        record["result"] = "failed"
        record["detail"]["error"] = type(exc).__name__ + ": " + L.scrub(str(exc))[:200]
        return record
    finally:
        if ws is not None:
            ws.close()
        record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        record["stop"] = stop(proc, job, stdin_close=True, grace=15.0)
        record["log_tail"] = tail(log, 800)
        if record["stop"]["alive_after"]:
            record["result"] = "failed"


# ---------------------------------------------------------------- orchestration
def residual(stage: Path, pids: list[int], ports: list[int]) -> dict:
    snap = L.process_snapshot()
    under = []
    for proc in snap["processes"]:
        path = proc.get("path") or ""
        if path and (L.same_path(path, stage) or path.casefold().startswith(str(stage).casefold().rstrip("\\") + "\\")):
            under.append(proc)
    listeners = [item for item in L.netstat_listeners() if item["port"] in ports]
    return {"stage_processes": L.scrub_tree(under), "listeners": listeners, "our_pids": pids,
            "clean": not under and not listeners}


def run(stage: Path, case: str, out: Path, *, stage_diff: Path | None, allow_unverified: bool, work_root: Path | None,
        timeout: float, keep_work: bool, events: L.EventStream | None) -> tuple[dict, int]:
    if case not in CASES:
        raise L.LabError(f"unknown case {case!r}; known: {', '.join(CASES)}")
    stage = stage.resolve()
    report: dict[str, Any] = {"schema": "aivela.p4-probe/1", "generated_at": L.now_iso(), "run_id": events.run_id if events else None,
                              "stage": stage, "case": case, "level": "L1", "steps": [], "not_run": [], "residual": None}
    if not stage.is_dir():
        report.update(verdict="blocked")
        report["not_run"].append({"step": "*", "reason": "stage missing"})
        L.write_json(out / "probe.json", report)
        return report, L.EXIT_BLOCKED
    verified = False
    if stage_diff is not None:
        try:
            diff = L.read_json(stage_diff)
            verified = diff.get("verdict") == "verified" and L.same_path(diff.get("stage", ""), stage)
            if not verified:
                report["not_run"].append({"step": "*", "reason": f"stage-diff verdict is {diff.get('verdict')!r}, not 'verified' for this stage"})
        except (OSError, ValueError) as exc:
            report["not_run"].append({"step": "*", "reason": f"stage-diff unreadable: {exc}"})
    if not verified and not allow_unverified:
        if not report["not_run"]:
            report["not_run"].append({"step": "*", "reason": "stage not verified against a frozen manifest"})
        report["verdict"] = "blocked"
        report["note"] = "No process was started: pass --stage-diff with verdict=verified, or --allow-unverified for a diagnostic run."
        L.write_json(out / "probe.json", report)
        return report, L.EXIT_BLOCKED
    report["stage_verified"] = verified
    report["allow_unverified"] = bool(allow_unverified and not verified)
    python = stage / "brain" / "python" / "python.exe"
    opencode = stage / "resources" / "opencode.exe"
    if work_root is not None and not work_root.is_dir():
        raise L.LabError(f"--work-root must be an existing directory: {work_root}")
    root = PrivateRoot(work_root)
    report["isolation"] = root.describe()
    report["level"] = "L2"
    pids: list[int] = []
    ports: list[int] = []
    try:
        if python.is_file():
            report["steps"].append(probe_python_socket(python, root, timeout))
            report["steps"].append(probe_python_asyncio(python, root, timeout))
            job = L._KillJob()
            try:
                report["steps"].append(probe_websocket(python, root, timeout, job))
            finally:
                job.close()
            job = L._KillJob()
            try:
                report["steps"].append(probe_host_protocol(python, stage, root, max(timeout, 30.0), job))
            finally:
                job.close()
        else:
            report["not_run"].append({"step": "python_socket/python_asyncio/websocket/host_protocol", "reason": "brain\\python\\python.exe missing"})
        if opencode.is_file():
            job = L._KillJob()
            try:
                report["steps"].append(probe_opencode(opencode, root, timeout, job, PINNED_OPENCODE))
            finally:
                job.close()
        else:
            report["not_run"].append({"step": "opencode", "reason": "resources\\opencode.exe missing"})
        report["not_run"].append({"step": "native_host_launch",
                                   "reason": "Aivela.exe opens a visible window and WebView2; not authorized this round (needs a disposable desktop)"})
        for item in report["steps"]:
            if item.get("listener_pid"):
                pids.append(item["listener_pid"])
            if item.get("address"):
                ports.append(int(str(item["address"]).rsplit(":", 1)[-1]))
            control = (item.get("detail") or {}).get("control") or {}
            if control.get("port"):
                ports.append(int(control["port"]))
        time.sleep(0.5)
        report["residual"] = residual(stage, pids, ports)
    finally:
        report["work_cleanup"] = {"kept": keep_work}
        if not keep_work:
            report["work_cleanup"].update(root.cleanup())
        else:
            report["work_cleanup"]["root"] = root.root
    failed = [s["step"] for s in report["steps"] if s["result"] != "ok"]
    report["verdict"] = "partial" if (failed or report["not_run"]) else "ok"
    report["failed_steps"] = failed
    report = L.scrub_tree(report)
    L.write_json(out / "probe.json", report)
    if events:
        events.emit("loopback.checked", "failed" if failed else ("blocked" if report["not_run"] else "ok"), level="L2", source="process",
                    check="probe", case=case, steps={s["step"]: s["result"] for s in report["steps"]},
                    connect={s["step"]: s["connect"] for s in report["steps"]},
                    handshake={s["step"]: s["handshake"] for s in report["steps"]},
                    residual_clean=(report.get("residual") or {}).get("clean"), not_run=[n["step"] for n in report["not_run"]],
                    stage_verified=verified)
    if failed or (report.get("residual") or {}).get("clean") is False:
        return report, L.EXIT_FAIL
    return report, L.EXIT_BLOCKED if report["not_run"] else L.EXIT_OK
