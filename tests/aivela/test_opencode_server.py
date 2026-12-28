"""The server lifecycle: a loopback child with a private password, an
allowlisted environment, and only its own process ever stopped."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from aivela.runtime.opencode import server as server_mod
from aivela.runtime.opencode.server import (
    ENV_ALLOWLIST,
    OpenCodeServer,
    OpenCodeServerError,
    ServerConfig,
    child_env,
)


class FakeProc:
    def __init__(self, *, exit_code=None, hang=False):
        self.exit_code = exit_code
        self.hang = hang
        self.pid = 4242
        self.terminated = 0
        self.killed = 0
        self.returncode = exit_code

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated += 1
        if not self.hang:
            self.returncode = 0

    def kill(self):
        self.killed += 1
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


class SpawnSpy:
    def __init__(self, proc):
        self.proc = proc
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        return self.proc


def config(tmp_path: Path) -> ServerConfig:
    exe = tmp_path / "opencode.exe"
    exe.write_bytes(b"MZ")
    return ServerConfig(
        executable=str(exe),
        workdir=tmp_path / "work",
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
    )


def healthy(monkeypatch, *, version="1.19.6"):
    class FakeClient:
        def __init__(self, base_url, password):
            self.base_url, self.password = base_url, password

        async def health(self):
            return {"healthy": True, "version": version}

        async def aclose(self):
            pass

    monkeypatch.setattr(server_mod, "OpenCodeClient", FakeClient, raising=False)
    # `_wait_healthy` imports the name from the client module at call time.
    import aivela.runtime.opencode.client as client_mod

    monkeypatch.setattr(client_mod, "OpenCodeClient", FakeClient)


def test_child_environment_is_an_allowlist_plus_the_instance_settings(tmp_path):
    cfg = config(tmp_path)
    cfg.extra_env = {"DEEPSEEK_API_KEY": "dummy-key"}
    environ = {
        "PATH": "p",
        "SYSTEMROOT": "C:/Windows",
        "API_KEY": "secret",
        "DEEPSEEK_API_KEY": "parent-key-not-copied",
        "HTTPS_PROXY": "http://x",
    }
    env = child_env(cfg, "pw-0123456789abcdef0123456789abcdef", environ)
    assert env["PATH"] == "p" and env["SYSTEMROOT"] == "C:/Windows"
    assert "API_KEY" not in env and "HTTPS_PROXY" not in env
    assert env["DEEPSEEK_API_KEY"] == "dummy-key"  # explicit extra_env only
    assert env["OPENCODE_SERVER_PASSWORD"] == "pw-0123456789abcdef0123456789abcdef"
    assert env["OPENCODE_CONFIG_DIR"] == str(cfg.config_dir)
    assert env["OPENCODE_DATA_DIR"] == str(cfg.data_dir)
    for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        assert Path(env[key]).is_relative_to(cfg.data_dir), key
    # Every key is allowlisted, an explicit extra_env credential, or an
    # OpenCode/XDG setting; nothing else from the parent is copied.
    assert all(k in ENV_ALLOWLIST or k in cfg.extra_env or k.startswith(("OPENCODE_", "XDG_")) for k in env)


@pytest.mark.parametrize(
    "extra",
    [
        {"OPENCODE_SERVER_PASSWORD": "override"},
        {"OPENCODE_CONFIG_DIR": "elsewhere"},
        {"OPENCODE_DATA_DIR": "elsewhere"},
        {"XDG_DATA_HOME": "elsewhere"},
        {"OPENCODE_DISABLE_AUTOUPDATE": "0"},
        {"not a name": "x"},
        {"DEEPSEEK_API_KEY": 123},
    ],
)
def test_extra_env_cannot_override_isolation_or_be_malformed(tmp_path, extra):
    cfg = config(tmp_path)
    cfg.extra_env = extra
    with pytest.raises(ValueError):
        child_env(cfg, "pw-0123456789abcdef0123456789abcdef", {})


def test_start_passes_the_password_in_the_environment_only(tmp_path, monkeypatch):
    healthy(monkeypatch)
    proc = FakeProc()
    spy = SpawnSpy(proc)
    cfg = config(tmp_path)
    cfg.extra_env = {"DEEPSEEK_API_KEY": "dummy-key"}
    srv = OpenCodeServer(cfg, spawn=spy, environ={"PATH": "p", "SECRET_TOKEN": "do-not-pass"})
    info = asyncio.run(srv.start())
    argv, kw = spy.calls[0]
    assert argv[:2] == [cfg.executable, "serve"]
    assert "--hostname" in argv and "127.0.0.1" in argv
    assert "--port" in argv and str(srv.port) in argv
    assert "--pure" in argv
    # The password and credential never appear on the command line.
    assert srv.password not in argv and all(srv.password not in a for a in argv)
    assert "dummy-key" not in argv and all("dummy-key" not in a for a in argv)
    assert kw["env"]["OPENCODE_SERVER_PASSWORD"] == srv.password
    assert kw["env"]["DEEPSEEK_API_KEY"] == "dummy-key"
    assert kw["env"]["XDG_DATA_HOME"] == str(cfg.data_dir / "xdg-data")
    assert "SECRET_TOKEN" not in kw["env"]
    assert kw["cwd"] == str(cfg.workdir)
    assert cfg.workdir.is_dir() and cfg.config_dir.is_dir() and cfg.data_dir.is_dir()
    assert info.version == "1.19.6" and info.base_url.startswith("http://127.0.0.1:")
    asyncio.run(srv.stop())


def test_stop_terminates_its_own_child_and_nothing_else(tmp_path, monkeypatch):
    healthy(monkeypatch)
    proc = FakeProc(hang=True)
    srv = OpenCodeServer(config(tmp_path), spawn=SpawnSpy(proc), environ={})
    asyncio.run(srv.start())
    asyncio.run(srv.stop())
    assert proc.terminated == 1 and proc.killed == 1
    # A second stop is harmless.
    asyncio.run(srv.stop())
    assert proc.terminated == 1


def test_a_child_that_exits_is_reported_and_stopped(tmp_path, monkeypatch):
    class Unhealthy:
        def __init__(self, base_url, password):
            pass

        async def health(self):
            raise server_mod.OpenCodeServerError("unreachable") if False else AssertionError("not used")

    proc = FakeProc(exit_code=3)
    cfg = config(tmp_path)
    cfg.startup_timeout_s = 0.2
    srv = OpenCodeServer(cfg, spawn=SpawnSpy(proc), environ={})

    async def run():
        with pytest.raises(OpenCodeServerError, match="exited with code 3"):
            await srv.start()
        assert srv.proc is None  # stopped, and forgotten

    # The health probe is never reached: the child is already gone.
    asyncio.run(run())


def test_first_stalled_health_request_retries_same_child(tmp_path, monkeypatch):
    import aivela.runtime.opencode.client as client_mod

    calls = []

    async def health(self):
        calls.append(self)
        if len(calls) == 1:
            await asyncio.Event().wait()
        return {"version": "test"}

    monkeypatch.setattr(client_mod.OpenCodeClient, "health", health)
    cfg = config(tmp_path)
    cfg.startup_timeout_s = 5
    srv = OpenCodeServer(cfg, spawn=SpawnSpy(FakeProc()), environ={})

    async def run():
        try:
            assert (await srv.start()).version == "test"
            assert len(calls) == 2 and calls[0] is calls[1]
        finally:
            await srv.stop()

    asyncio.run(run())


def test_stalled_health_request_cannot_outlive_startup_deadline(tmp_path, monkeypatch):
    import aivela.runtime.opencode.client as client_mod

    async def stall(self):
        await asyncio.Event().wait()

    monkeypatch.setattr(client_mod.OpenCodeClient, "health", stall)
    cfg = config(tmp_path)
    cfg.startup_timeout_s = 0.1
    proc = FakeProc()
    srv = OpenCodeServer(cfg, spawn=SpawnSpy(proc), environ={})
    with pytest.raises(OpenCodeServerError, match="loopback access"):
        asyncio.run(asyncio.wait_for(srv.start(), 3))
    assert srv.proc is None and proc.poll() is not None


def test_a_child_that_never_becomes_healthy_is_stopped_and_named(tmp_path, monkeypatch):
    import aivela.runtime.opencode.client as client_mod

    class NeverHealthy:
        def __init__(self, base_url, password):
            self.password = password

        async def health(self):
            raise client_mod.OpenCodeError("connection refused")

        async def aclose(self):
            pass

    monkeypatch.setattr(client_mod, "OpenCodeClient", NeverHealthy)
    proc = FakeProc(hang=True)
    cfg = config(tmp_path)
    cfg.startup_timeout_s = 0.1
    srv = OpenCodeServer(cfg, spawn=SpawnSpy(proc), environ={}, sleep=_no_sleep)
    # The child printed something that happens to contain the password: it
    # is redacted from what the error says.
    cfg.workdir.mkdir(parents=True, exist_ok=True)
    (cfg.workdir / "opencode-serve.log").write_text(f"token {srv.password} bad\n", encoding="utf-8")

    async def run():
        with pytest.raises(OpenCodeServerError, match="did not become healthy") as e:
            await srv.start()
        return str(e.value)

    message = asyncio.run(run())
    assert srv.password not in message and "<redacted>" in message
    assert proc.terminated == 1 and srv.proc is None


async def _no_sleep(_):
    return None


def test_a_missing_executable_is_refused_before_anything_is_spawned(tmp_path):
    cfg = ServerConfig(
        executable=str(tmp_path / "missing.exe"),
        workdir=tmp_path / "w",
        config_dir=tmp_path / "c",
        data_dir=tmp_path / "d",
    )
    spy = SpawnSpy(FakeProc())
    with pytest.raises(OpenCodeServerError, match="not found"):
        asyncio.run(OpenCodeServer(cfg, spawn=spy, environ={}).start())
    assert spy.calls == []


@pytest.mark.skipif(not os.environ.get("AIVELA_OPENCODE_BIN"), reason="set AIVELA_OPENCODE_BIN for the real binary")
def test_the_real_binary_starts_healthily_and_stops(tmp_path):
    """Runs against the pinned binary when its path is given: version gate,
    a session, and a clean stop of the child this test started."""
    from aivela.runtime.opencode.client import OPENCODE_VERSION, OpenCodeClient

    cfg = ServerConfig(
        executable=os.environ["AIVELA_OPENCODE_BIN"],
        workdir=tmp_path / "work",
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
    )

    async def run():
        async with OpenCodeServer(cfg) as srv:
            async with OpenCodeClient(srv.base_url, srv.password) as client:
                health = await client.health()
                client.check_version(health)
                session = await client.create_session("aivela test")
                return health["version"], session["id"], srv.proc.pid

    version, sid, pid = asyncio.run(run())
    assert version == OPENCODE_VERSION and sid.startswith("ses_")
    # The child is gone afterwards; only the pid this test started is checked.
    if sys.platform == "win32":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        exit_code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        ctypes.windll.kernel32.CloseHandle(handle)
        assert exit_code.value != 259  # STILL_ACTIVE


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job object")
def test_abrupt_brain_exit_reaps_owned_windows_child(tmp_path):
    import win32api
    import win32con
    import win32event

    # Keep a process handle before allowing the parent to exit. This avoids
    # polling a PID that Windows could have reassigned.
    code = """
import os, sys, subprocess
from aivela.runtime.opencode.server import _spawn
p = _spawn([sys.executable, "-c", "import time; time.sleep(30)"],
           cwd=os.getcwd(), env=dict(os.environ), stdout=subprocess.DEVNULL,
           stderr=subprocess.DEVNULL)
print(p.pid, flush=True)
sys.stdin.readline()
os._exit(0)
"""
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"))
    with subprocess.Popen(
        [sys.executable, "-c", code], cwd=tmp_path, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as parent:
        try:
            child = win32api.OpenProcess(win32con.SYNCHRONIZE, False, int(parent.stdout.readline()))
        finally:
            parent.stdin.close()
        try:
            assert parent.wait(timeout=5) == 0
            assert win32event.WaitForSingleObject(child, 5000) == win32event.WAIT_OBJECT_0
        finally:
            child.Close()


def test_log_tail_redacts_the_password_and_explicit_credentials(tmp_path):
    cfg = config(tmp_path)
    cfg.extra_env = {"DEEPSEEK_API_KEY": "dummy-secret-value"}
    srv = OpenCodeServer(cfg, spawn=SpawnSpy(FakeProc()), environ={})
    cfg.workdir.mkdir(parents=True, exist_ok=True)
    (cfg.workdir / "opencode-serve.log").write_text(
        f"pw={srv.password} key=dummy-secret-value other=ok\n", encoding="utf-8"
    )
    srv._log_file = cfg.workdir / "opencode-serve.log"
    tail = srv.log_tail()
    assert srv.password not in tail and "dummy-secret-value" not in tail
    assert tail.count("<redacted>") == 2 and "other=ok" in tail
