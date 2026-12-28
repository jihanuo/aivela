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
import re
import secrets
import socket
import subprocess
import sys
from dataclasses import dataclass, field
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

DEFAULT_STARTUP_TIMEOUT_S = 60.0

# Variables the child's environment owns. extra_env may never override them.
_ISOLATION_ENV_NAMES = (
    "OPENCODE_SERVER_PASSWORD",
    "OPENCODE_CONFIG_DIR",
    "OPENCODE_DATA_DIR",
    "OPENCODE_DISABLE_AUTOUPDATE",
    "OPENCODE_DISABLE_PROJECT_CONFIG",
    "OPENCODE_DISABLE_CLAUDE_CODE",
    "OPENCODE_DISABLE_EXTERNAL_SKILLS",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "XDG_CACHE_HOME",
)
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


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
    # Explicit credential variables only (for example DEEPSEEK_API_KEY).
    # Nothing is copied from the parent environment; the bootstrap builds
    # this from provider_credential_env() + os.environ.
    extra_env: dict[str, str] = field(default_factory=dict)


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


def _validated_extra_env(extra: dict[str, str]) -> dict[str, str]:
    """Validate explicit child variables: named variables, never isolation."""
    if not isinstance(extra, dict):
        raise ValueError("extra_env must be an object of explicit environment variables")
    out: dict[str, str] = {}
    for key, value in extra.items():
        if not isinstance(key, str) or not _ENV_NAME_RE.match(key):
            raise ValueError(f"extra_env key is not a variable name: {key!r}")
        if key in _ISOLATION_ENV_NAMES or key.startswith("OPENCODE_") or key.startswith("XDG_"):
            raise ValueError(f"extra_env may not override the isolated variable {key}")
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError(f"extra_env[{key}] must be a string without NUL")
        out[key] = value
    return out


def _instance_env(config: ServerConfig, password: str) -> dict[str, str]:
    data = config.data_dir
    return {
        "OPENCODE_SERVER_PASSWORD": password,
        "OPENCODE_CONFIG_DIR": str(config.config_dir),
        "OPENCODE_DATA_DIR": str(data),
        # OPENCODE_DATA_DIR is not honoured by 1.19.6 in every path; the XDG
        # roots are (verified: DB, logs, locks, cache all stay under data_dir).
        "XDG_CONFIG_HOME": str(data / "xdg-config"),
        "XDG_DATA_HOME": str(data / "xdg-data"),
        "XDG_STATE_HOME": str(data / "xdg-state"),
        "XDG_CACHE_HOME": str(data / "xdg-cache"),
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
        "OPENCODE_DISABLE_CLAUDE_CODE": "1",
        "OPENCODE_DISABLE_EXTERNAL_SKILLS": "1",
    }


def child_env(config: ServerConfig, password: str, environ: dict[str, str]) -> dict[str, str]:
    """The child's environment: allowlist + explicit extra_env + isolation.

    ``environ`` is passed in so the rule is testable without a process. The
    parent environment is never copied wholesale; ``config.extra_env`` is
    the only way a credential (for example ``DEEPSEEK_API_KEY``) reaches the
    child, and the child's own isolation variables cannot be overridden.
    """
    env = {k: environ[k] for k in config.env_allowlist if k in environ}
    env.update(_validated_extra_env(config.extra_env))
    env.update(_instance_env(config, password))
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
                    # A filtered local port may stall a single HTTP request
                    # longer than the entire startup budget.
                    # Keep enough budget to retry an initially stalled local connection.
                    async with asyncio.timeout_at(min(deadline, asyncio.get_running_loop().time() + 2.0)):
                        health = await client.health()
                except TimeoutError:
                    last = "local health probe timed out; check loopback access for opencode.exe"
                except OpenCodeError as exc:
                    last = str(exc)
                else:
                    return str(health.get("version") or "unknown")
                await self._sleep(min(0.25, max(0.0, deadline - asyncio.get_running_loop().time())))
        finally:
            await client.aclose()
        raise OpenCodeServerError(f"OpenCode did not become healthy in {timeout_s:.0f}s ({last}): {self.log_tail()}")

    def log_tail(self, limit: int = 600) -> str:
        """The end of the child's output, with every secret removed."""
        if self._log_file is None:
            return ""
        try:
            text = self._log_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        secrets = [self.password, *self.config.extra_env.values()]
        for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
            text = text.replace(secret, "<redacted>")
        return text[-limit:]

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
        job = getattr(proc, "_aivela_job", None)
        if job is not None:
            job.Close()
            proc._aivela_job = None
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
    if sys.platform != "win32":
        return subprocess.Popen(argv, cwd=cwd, env=env, stdout=stdout, stderr=stderr)

    # The Windows brain can be terminated on stdin EOF, bypassing asyncio
    # cleanup. Keep the sole, non-inheritable job handle in this process so
    # Windows reaps our engine and its MCP descendants even on abrupt exit.
    import win32job
    import pywintypes

    proc = None
    try:
        # pywin32 312 requires a string; use a unique session-local name.
        job = win32job.CreateJobObject(None, "Local\\Aivela-" + os.urandom(24).hex())
        kind = win32job.JobObjectExtendedLimitInformation
        limits = win32job.QueryInformationJobObject(job, kind)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, kind, limits)
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=stdout, stderr=stderr,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        win32job.AssignProcessToJobObject(job, int(proc._handle))
        proc._aivela_job = job
        return proc
    except pywintypes.error as exc:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        raise OSError(f"cannot supervise OpenCode child on Windows: {exc.winerror}") from exc
