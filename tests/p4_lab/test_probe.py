"""probe: the stage's own programs on 127.0.0.1 dynamic ports, in a private
root, with connect and handshake as separate columns. Real child processes are
started here (L2); every one of them is stopped and the residual is checked.
The native host (Aivela.exe) is never launched: that step is reported as not
run, so the probe never claims a full pass."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from p4_lab.conftest import HISTORICAL_STAGE, build_fixture_stage, lab, run_cli

P = lab("probe")
L = lab("_p4lab")


def _events(out: Path):
    out.mkdir(parents=True, exist_ok=True)
    return L.EventStream(out / "events.jsonl", "run-probe")


def _alive(pid: int) -> bool:
    import ctypes
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    code = ctypes.c_ulong()
    ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(handle)
    return code.value == 259  # STILL_ACTIVE


def test_websocket_client_handshake_and_echo_in_process():
    """The stdlib RFC 6455 client against a real websockets server (same library as the brain)."""
    import websockets

    received = []
    stop = threading.Event()

    async def echo(ws):
        async for message in ws:
            received.append(message)
            await ws.send(message)

    def serve(ready: threading.Event):
        async def main():
            import websockets.asyncio.server as ws_server
            async with ws_server.serve(echo, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                ready.port = port
                ready.set()
                while not stop.is_set():
                    await asyncio.sleep(0.05)
        asyncio.run(main())

    ready = threading.Event()
    thread = threading.Thread(target=serve, args=(ready,), daemon=True)
    thread.start()
    assert ready.wait(10)
    client = P.WebSocketClient("127.0.0.1", ready.port, "/v1/session", timeout=5)
    try:
        client.connect()
        assert client.accepted
        client.send_text("hello-探针")
        assert client.recv_text(5) == "hello-探针"
        assert received == ["hello-探针"]
    finally:
        client.close()
        stop.set()
        thread.join(5)


def test_websocket_client_separates_connect_from_handshake():
    """A plain HTTP server accepts TCP but refuses the upgrade: connect ok, handshake failed."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def serve():
        try:
            conn, _ = server.accept()
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
            conn.close()
        except OSError:
            pass

    threading.Thread(target=serve, daemon=True).start()
    client = P.WebSocketClient("127.0.0.1", port, "/v1/session", timeout=5)
    with pytest.raises(ConnectionError, match="upgrade refused"):
        client.connect()
    assert not client.accepted
    server.close()


def test_unexpected_listeners_flag_non_loopback_and_foreign_ports(monkeypatch):
    monkeypatch.setattr(P, "listeners_of", lambda pid: [{"host": "127.0.0.1", "port": 10, "pid": pid},
                                                        {"host": "0.0.0.0", "port": 10, "pid": pid},
                                                        {"host": "127.0.0.1", "port": 11, "pid": pid}])
    bad = P.unexpected_listeners(4242, {10})
    assert bad == [{"host": "0.0.0.0", "port": 10, "pid": 4242}, {"host": "127.0.0.1", "port": 11, "pid": 4242}]
    assert P.unexpected_listeners(4242, {10, 11}) == [{"host": "0.0.0.0", "port": 10, "pid": 4242}]


def test_service_start_timeout_is_reported_and_the_child_is_stopped(tmp_path, monkeypatch):
    """A "server" that never listens: the probe times out at the connect column,
    stops only its own child and leaves nothing behind."""
    spawned = []

    def fake_spawn(argv, *, env, cwd, log, stdin=False):
        proc = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(300)"], env=env, cwd=str(cwd),
                                stdin=subprocess.PIPE if stdin else subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=L.CREATE_NO_WINDOW)
        spawned.append(proc)
        return proc

    monkeypatch.setattr(P, "spawn", fake_spawn)
    monkeypatch.setattr(L, "free_port", lambda host="127.0.0.1": _closed_port())
    monkeypatch.setattr(P, "http_call", lambda *a, **k: pytest.fail("no HTTP call may happen before a connect"))
    root = P.PrivateRoot(tmp_path)
    try:
        job = L._KillJob()
        record = P.probe_opencode(tmp_path / "opencode.exe", root, timeout=2, job=job, pinned="1.19.6")
        job.close()
        assert record["result"] == "timeout" and record["connect"] == "timeout" and record["handshake"] == "not_run"
        assert record["stop"]["alive_after"] is False and spawned and spawned[0].poll() is not None
        assert not _alive(record["listener_pid"])
        assert record["address"].startswith("127.0.0.1:")
    finally:
        root.cleanup()
    assert not root.root.exists()


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_private_root_env_never_copies_the_real_profile(tmp_path):
    root = P.PrivateRoot(tmp_path)
    try:
        env = root.env({})
        assert set(env) >= {"PATH", "SYSTEMROOT", "TEMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA"}
        assert env["APPDATA"].startswith(str(root.root)) and env["LOCALAPPDATA"].startswith(str(root.root))
        assert env["USERPROFILE"].startswith(str(root.root)) and env["TEMP"].startswith(str(root.root))
        assert "DEEPSEEK_API_KEY" not in env and "FREEFALL_OWNER_TOKEN" not in env
        for name in os.environ:
            if name.endswith("_API_KEY") or name in ("FREEFALL_OWNER_TOKEN", "PYTHONPATH"):
                assert name not in env
        brain = root.brain_env("t" * 64, tmp_path)
        assert brain["DEEPSEEK_API_KEY"] == P.PLACEHOLDER_KEY and brain["FREEFALL_EXIT_WITH_APP"] == "1"
        opencode = root.opencode_env("pw")
        assert opencode["OPENCODE_SERVER_PASSWORD"] == "pw" and opencode["OPENCODE_DISABLE_AUTOUPDATE"] == "1"
        assert opencode["XDG_DATA_HOME"].startswith(str(root.root))
    finally:
        root.cleanup()


def test_probe_refuses_to_start_anything_for_an_unverified_stage(tmp_path, system_pe_sources):
    stage = build_fixture_stage(tmp_path / "fx", system_pe_sources)
    out = tmp_path / "o"
    events = _events(out)
    try:
        report, code = P.run(stage, "local-only", out, stage_diff=None, allow_unverified=False, work_root=None, timeout=10, keep_work=False, events=events)
    finally:
        events.close()
    assert code == L.EXIT_BLOCKED and report["verdict"] == "blocked" and report["steps"] == []
    assert report["not_run"] and "No process was started" in report["note"]
    diff_file = out / "stage-diff.json"
    diff_file.write_text(json.dumps({"verdict": "candidate_only", "stage": str(stage)}), encoding="utf-8")
    events = _events(out)
    try:
        report, code = P.run(stage, "local-only", out, stage_diff=diff_file, allow_unverified=False, work_root=None, timeout=10, keep_work=False, events=events)
    finally:
        events.close()
    assert code == L.EXIT_BLOCKED and report["steps"] == []
    assert "not 'verified'" in report["not_run"][0]["reason"]


def test_unknown_case_and_missing_stage_are_refused(tmp_path):
    out = tmp_path / "o"
    events = _events(out)
    try:
        with pytest.raises(L.LabError, match="unknown case"):
            P.run(tmp_path, "lan-open", out, stage_diff=None, allow_unverified=True, work_root=None, timeout=5, keep_work=False, events=events)
        report, code = P.run(tmp_path / "missing", "local-only", out, stage_diff=None, allow_unverified=True, work_root=None, timeout=5, keep_work=False, events=events)
    finally:
        events.close()
    assert code == L.EXIT_BLOCKED and report["verdict"] == "blocked"


def test_probe_runs_the_fixture_python_layers_and_reports_the_rest(tmp_path, system_pe_sources):
    """socket / asyncio / websocket run for real on the fixture interpreter; the
    OpenCode stand-in fails to start; the brain (working tree) answers the owner
    handshake but cannot reach runtime.ready with the stand-in engine."""
    stage = build_fixture_stage(tmp_path / "fx", system_pe_sources)
    out = tmp_path / "o"
    (tmp_path / "work").mkdir()
    events = _events(out)
    try:
        report, code = P.run(stage, "local-only", out, stage_diff=None, allow_unverified=True, work_root=tmp_path / "work", timeout=15, keep_work=False, events=events)
    finally:
        events.close()
    steps = {s["step"]: s for s in report["steps"]}
    assert code == L.EXIT_FAIL and report["verdict"] == "partial" and report["level"] == "L2"
    assert report["allow_unverified"] is True and report["stage_verified"] is False
    for name in ("python_socket", "python_asyncio", "python_websocket"):
        assert steps[name]["result"] == "ok", steps[name]
        assert steps[name]["connect"] == "ok" and steps[name]["handshake"] == "ok"
        assert steps[name]["address"].startswith("127.0.0.1:")
    assert steps["python_asyncio"]["detail"]["event_loop_init"] == "ok"
    assert steps["python_websocket"]["stop"]["alive_after"] is False
    assert steps["opencode"]["result"] in ("failed", "timeout") and steps["opencode"]["handshake"] != "ok"
    assert steps["opencode"]["connect"] != "ok"  # whoami.exe is not a server
    host = steps["host_protocol"]
    assert host["connect"] == "ok" and host["handshake"] == "ok" and host["detail"]["owner_proof_verified"] is True
    assert (host["result"] == "failed" and "stopped_reason" in host["detail"]) or host["result"] == "ok"
    assert host["stop"]["alive_after"] is False
    assert [n["step"] for n in report["not_run"]] == ["native_host_launch"]
    assert report["residual"]["clean"] is True and report["residual"]["stage_processes"] == []
    assert report["work_cleanup"]["removed"] is True and not any((tmp_path / "work").iterdir())
    assert os.environ.get("USERNAME", "\0") not in json.dumps(report)
    lines = [json.loads(line) for line in (out / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    last = lines[-1]
    assert last["event"] == "loopback.checked" and last["result"] == "failed" and last["level"] == "L2"
    assert set(last["steps"]) == {"python_socket", "python_asyncio", "python_websocket", "host_protocol", "opencode"}


@pytest.mark.skipif(not HISTORICAL_STAGE.is_dir(), reason="historical R1 install not on this machine")
def test_historical_r1_probe_passes_every_layer_except_the_unlaunched_host(tmp_path):
    """The real bundled Python 3.12.14, OpenCode 1.19.6 and brain: L2, diagnostic only."""
    out = tmp_path / "o"
    events = _events(out)
    try:
        report, code = P.run(HISTORICAL_STAGE, "local-only", out, stage_diff=None, allow_unverified=True, work_root=None, timeout=30, keep_work=False, events=events)
    finally:
        events.close()
    steps = {s["step"]: s for s in report["steps"]}
    assert all(steps[name]["result"] == "ok" for name in ("python_socket", "python_asyncio", "python_websocket", "opencode", "host_protocol")), report
    assert all(steps[name]["connect"] == "ok" and steps[name]["handshake"] == "ok" for name in steps)
    assert steps["opencode"]["detail"]["version"] == "1.19.6" and steps["opencode"]["detail"]["empty_session"] is True
    assert steps["host_protocol"]["detail"]["owner_proof_verified"] is True
    assert steps["host_protocol"]["detail"]["control_calls"]["status"]["value"]["queue"] == []
    assert steps["host_protocol"]["detail"]["unexpected_listeners"] == []
    assert steps["host_protocol"]["stop"]["exit_code"] == 15  # stdin closed: the documented Windows exit path
    assert report["residual"]["clean"] is True and report["work_cleanup"]["removed"] is True
    # A skipped real launch is never a pass: the overall verdict stays partial with exit 2.
    assert code == L.EXIT_BLOCKED and report["verdict"] == "partial" and report["failed_steps"] == []
    assert [n["step"] for n in report["not_run"]] == ["native_host_launch"]
    assert os.environ.get("USERNAME", "\0") not in json.dumps(report)


@pytest.mark.skipif(not HISTORICAL_STAGE.is_dir(), reason="historical R1 install not on this machine")
def test_historical_cli_probe_requires_allow_unverified(tmp_path):
    code, evidence, out, err = run_cli(["probe", "--stage", str(HISTORICAL_STAGE), "--timeout", "30"], tmp_path / "cli1")
    assert code == L.EXIT_BLOCKED and '"verdict": "blocked"' in out
    code, evidence, out, err = run_cli(["probe", "--stage", str(HISTORICAL_STAGE), "--allow-unverified", "--timeout", "30"], tmp_path / "cli2")
    assert code == L.EXIT_BLOCKED and evidence["level"] == "L2" and evidence["verdict"] == "partial"
    assert '"native_host_launch"' in out
