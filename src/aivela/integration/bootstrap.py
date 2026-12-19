"""Startup injection (P1): what the app wires together when it starts.

Three independent switches (guide 8.3) decide what exists, so a failure or
a rollback in one leaves the others alone:

- ``planner_backend``: ``native`` (default) or ``opencode``.
- ``desktop_state_enabled``: the structured desktop view and its tools.
- ``task_control_enabled``: the background task table and the action journal.

The journal migration runs first. If it fails, the new features stay off
and the old database is kept; the native planner keeps working. The OpenCode
child is started only for the ``opencode`` backend, and only when an
explicit executable path is configured.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

from ..runtime.opencode.backend import OpenCodeBackend
from ..runtime.opencode.client import OpenCodeClient
from ..runtime.opencode.server import OpenCodeServer, ServerConfig
from ..tasks.journal import JournalMigrationError, TaskJournal, open_journal
from .mcp import ToolPolicy, opencode_mcp_config, restricted_bridge, write_opencode_config
from .selflock import TaskRuntime

PLANNER_BACKENDS = ("native", "opencode")


@dataclass
class Settings:
    planner_backend: str = "native"
    desktop_state_enabled: bool = False
    task_control_enabled: bool = False
    opencode_bin: str | None = None

    @classmethod
    def from_config(cls, cfg: dict) -> "Settings":
        backend = cfg.get("planner_backend", "native")
        if backend not in PLANNER_BACKENDS:
            raise ValueError(f"planner_backend must be one of {PLANNER_BACKENDS}, not {backend!r}")
        unknown = set(cfg) - {"planner_backend", "desktop_state_enabled", "task_control_enabled", "opencode_bin"}
        if unknown:
            raise ValueError(f"unknown settings: {sorted(unknown)}")
        return cls(
            planner_backend=backend,
            desktop_state_enabled=bool(cfg.get("desktop_state_enabled", False)),
            task_control_enabled=bool(cfg.get("task_control_enabled", False)),
            opencode_bin=cfg.get("opencode_bin"),
        )


@dataclass
class Runtime:
    settings: Settings
    journal: TaskJournal | None = None
    server: OpenCodeServer | None = None
    client: OpenCodeClient | None = None
    backend: OpenCodeBackend | None = None
    tasks: TaskRuntime | None = None
    mcp_config: Path | None = None
    expected_session: str | None = None
    notes: list[str] = field(default_factory=list)

    def note(self, text: str) -> None:
        self.notes.append(text)

    async def close(self) -> None:
        if self.backend is not None:
            await self.backend.close()
        if self.client is not None:
            await self.client.aclose()
        if self.server is not None:
            await self.server.stop()
        # The config carries the brain token; remove it once its child is gone.
        if self.mcp_config is not None:
            self.mcp_config.unlink(missing_ok=True)
            self.mcp_config = None


async def bootstrap(
    settings: Settings,
    *,
    task_store=None,
    act=None,
    config_dir: str | Path | None = None,
    workdir: str | Path | None = None,
    data_dir: str | Path | None = None,
    mcp_port: int | None = None,
    mcp_token: str | None = None,
    tool_policy: ToolPolicy | None = None,
    mcp_python: str | None = None,
    expected_session: str | None = None,
) -> Runtime:
    """Wire the runtime. Every step is optional and independent; the native
    planner needs nothing but a Session and still works when all else fails."""
    rt = Runtime(settings)
    # 1. The journal: migrate first; on failure the new features stay off.
    if task_store is not None:
        try:
            rt.journal = open_journal(task_store)
        except JournalMigrationError as exc:
            rt.note(f"task journal disabled: {exc}")
            if settings.task_control_enabled:
                rt.note("task control is off because the journal is not available")
                settings.task_control_enabled = False
    elif settings.task_control_enabled:
        rt.note("task control is off: no task store was given")
        settings.task_control_enabled = False
    # 2. The backend: only an explicit executable starts an OpenCode child.
    if settings.planner_backend == "opencode":
        if not settings.opencode_bin:
            raise ValueError("planner_backend 'opencode' needs opencode_bin (the pinned executable path)")
        if not Path(settings.opencode_bin).is_file():
            raise ValueError(f"OpenCode executable not found: {settings.opencode_bin}")
        config = ServerConfig(
            executable=settings.opencode_bin,
            workdir=Path(workdir or ".") / "opencode-work",
            config_dir=Path(config_dir or ".") / "opencode-config",
            data_dir=Path(data_dir or ".") / "opencode-data",
        )
        rt.server = OpenCodeServer(config)
        rt.expected_session = expected_session
        # Prepare the restricted config before the child starts: OpenCode
        # reads it once at boot and does not reload it. This also replaces (or
        # removes) whatever an earlier crashed run left behind.
        prepared = prepare_opencode_config(
            config.config_dir,
            mcp_port=mcp_port,
            mcp_token=mcp_token,
            mcp_python=mcp_python,
            expected_session=expected_session,
        )
        rt.mcp_config = prepared
        try:
            await rt.server.start()
        except BaseException:
            # A failed startup must not leave a token-bearing config behind.
            if prepared is not None:
                prepared.unlink(missing_ok=True)
                rt.mcp_config = None
            raise
        rt.client = OpenCodeClient(rt.server.base_url, rt.server.password)
        rt.client.check_version(await rt.client.health())
        rt.backend = OpenCodeBackend(rt.client)
    elif settings.opencode_bin:
        rt.note("opencode_bin is set but planner_backend is native: nothing is started")
    # 3. The task table: only with a journal to record actions in.
    if settings.task_control_enabled and rt.journal is not None and act is not None:
        rt.tasks = TaskRuntime(act=act, journal=rt.journal)
    elif settings.task_control_enabled:
        rt.note("task control is off: it needs a journal and an act path")
        settings.task_control_enabled = False
    return rt


def prepare_opencode_config(
    config_dir: str | Path,
    *,
    mcp_port: int | None = None,
    mcp_token: str | None = None,
    mcp_python: str | None = None,
    expected_session: str | None = None,
) -> Path | None:
    """Write this instance's restricted config before OpenCode starts.

    Returns the written path, or None when no MCP server is configured and a
    stale ``opencode.json`` was removed instead. ``write_opencode_config``
    runs ``assert_restricted`` before anything reaches disk. The interpreter is
    the Brain process's own absolute executable unless the caller pinned one.
    """
    path = Path(config_dir) / "opencode.json"
    if mcp_port is None or mcp_token is None:
        path.unlink(missing_ok=True)
        return None
    python = str(Path(sys.executable).resolve()) if mcp_python is None else mcp_python
    mcp = opencode_mcp_config(mcp_port, mcp_token, python=python, expected_session=expected_session)
    return write_opencode_config(config_dir, mcp)
