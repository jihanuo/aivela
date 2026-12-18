"""One ``opencode serve`` child, bound to loopback, owned by this process.

The server is started with an instance-level random password (the child's
``OPENCODE_SERVER_PASSWORD``), an isolated working directory, config directory
and data directory, and an allowlist of environment variables: nothing else
from the parent reaches the child. Health is probed before the server is
declared ready; when the probe fails, the child this process started is
stopped and the error says what the child printed (without the password).

Only the child started here is ever stopped: the process handle is kept, and
an already-exited child is left alone.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

# What a child needs to start and to run a tool: no API keys, proxies or
# anything else of the parent's environment. Extended with the OpenCode
# directories and the password below.
ENV_ALLOWLIST = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "HOME",
    "APPDATA",
    "LOCALAPPDATA",
    "LANG",
    "LC_ALL",
    "TERM",
)

DEFAULT_STARTUP_TIMEOUT_S = 30.0


class OpenCodeServerError(RuntimeError):
    """The child could not be started or did not become healthy."""


@dataclass
class ServerConfig:
    """Where the child runs. All directories are created on start."""

    executable: str
    workdir: Path
    config_dir: Path
    data_dir: Path
    host: str = "127.0.0.1"
    startup_timeout_s: float = DEFAULT_STARTUP_TIMEOUT_S
    extra_args: tuple[str, ...] = ()
    env_allowlist: tuple[str, ...] = ENV_ALLOWLIST


@dataclass
class ServerInfo:
    base_url: str
    port: int
    version: str
    pid: int | None


def _free_port(host: str) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def child_env(config: ServerConfig, password: str, environ: dict[str, str]) -> dict[str, str]:
    """The child's environment: the allowlist plus the OpenCode settings.

    ``environ`` is passed in so the rule is testable without a process.
    """
    env = {k: environ[k] for k in config.env_allowlist if k in environ}
    env.update(
        {
            "OPENCODE_SERVER_PASSWORD": password,
            "OPENCODE_CONFIG_DIR": str(config.config_dir),
            "OPENCODE_DATA_DIR": str(config.data_dir),
            "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
            "OPENCODE_DISABLE_CLAUDE_CODE": "1",
            "OPENCODE_DISABLE_EXTERNAL_SKILLS": "1",
        }
    )
    return env


class OpenCodeServer:
    """Start, probe and stop one loopback OpenCode server child."""

    def __init__(self, config: ServerConfig, *, spawn=None, sleep=asyncio.sleep, environ=None):
        self.config = config
        self._spawn = spawn or _spawn
        self._sleep = sleep
        self._environ = dict(environ if environ is not None else os.environ)
        self.password = secrets.token_urlsafe(32)
        self.proc: subprocess.Popen | None = None
        self.port: int | None = None
        self._log_file: Path | None = None
        self._log_handle = None

    @property
    def base_url(self) -> str:
        if self.port is None:
            raise OpenCodeServerError("the server is not started")
        return f"http://{self.config.host}:{self.port}"

    async def start(self) -> ServerInfo:
        if self.proc is not None:
            raise OpenCodeServerError("the server is already started")
        config = self.config
        config.workdir.mkdir(parents=True, exist_ok=True)
        config.config_dir.mkdir(parents=True, exist_ok=True)
        config.data_dir.mkdir(parents=True, exist_ok=True)
        if not Path(config.executable).is_file():
            raise OpenCodeServerError(f"OpenCode executable not found: {config.executable}")
        self.port = _free_port(config.host)
        env = child_env(config, self.password, self._environ)
        # The password is an environment variable only: never an argument,
        # never a log line.
        argv = [
            config.executable,
            "serve",
            "--hostname",
            config.host,
            "--port",
            str(self.port),
            "--pure",
            *config.extra_args,
        ]
        self._log_file = config.workdir / "opencode-serve.log"
        handle = open(self._log_file, "ab")
        self._log_handle = handle
        try:
            self.proc = self._spawn(argv, cwd=str(config.workdir), env=env, stdout=handle, stderr=handle)
        except OSError as exc:
            self._close_log()
            raise OpenCodeServerError(f"could not start OpenCode: {exc}") from exc
        try:
            version = await self._wait_healthy(config.startup_timeout_s)
        except BaseException:
            await self.stop()
            raise
        return ServerInfo(self.base_url, self.port, version, self.proc.pid)

    async def _wait_healthy(self, timeout_s: float) -> str:
        from .client import OpenCodeClient, OpenCodeError

        client = OpenCodeClient(self.base_url, self.password)
        deadline = asyncio.get_running_loop().time() + timeout_s
        last = "no answer"
        try:
            while asyncio.get_running_loop().time() < deadline:
                if self.proc is not None and self.proc.poll() is not None:
                    raise OpenCodeServerError(
                        f"OpenCode exited with code {self.proc.returncode}: {self.log_tail()}"
                    )
                try:
                    health = await client.health()
                except OpenCodeError as exc:
                    last = str(exc)
                else:
                    return str(health.get("version") or "unknown")
                await self._sleep(0.25)
        finally:
            await client.aclose()
        raise OpenCodeServerError(f"OpenCode did not become healthy in {timeout_s:.0f}s ({last}): {self.log_tail()}")

    def log_tail(self, limit: int = 600) -> str:
        """The end of the child's output, with the password removed."""
        if self._log_file is None:
            return ""
        try:
            text = self._log_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return text[-limit:].replace(self.password, "<redacted>")

    async def stop(self) -> None:
        """Stop the child this process started; nothing else."""
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(None, proc.wait), 5)
            except (TimeoutError, OSError):
                pass
            if proc.poll() is None:
                proc.kill()
                try:
                    await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(None, proc.wait), 5)
                except (TimeoutError, OSError):
                    pass
        self._close_log()

    def _close_log(self) -> None:
        handle, self._log_handle = self._log_handle, None
        if handle is not None:
            handle.close()

    async def __aenter__(self) -> "OpenCodeServer":
        await self.start()
        return self

    async def __aexit__(self, *exc) -> bool:
        await self.stop()
        return False


def _spawn(argv, *, cwd, env, stdout, stderr) -> subprocess.Popen:
    kwargs = {}
    if sys.platform == "win32":
        # No new console window behind the app.
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(argv, cwd=cwd, env=env, stdout=stdout, stderr=stderr, **kwargs)
