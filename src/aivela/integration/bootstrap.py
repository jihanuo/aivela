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

from dataclasses import dataclass, field
from pathlib import Path

from ..runtime.opencode.backend import OpenCodeBackend
from ..runtime.opencode.client import OpenCodeClient
from ..runtime.opencode.server import OpenCodeServer, ServerConfig
from ..tasks.journal import JournalMigrationError, TaskJournal, open_journal
from .mcp import RestrictedBridge, ToolPolicy, opencode_mcp_config, write_opencode_config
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
        await rt.server.start()
        rt.client = OpenCodeClient(rt.server.base_url, rt.server.password)
        rt.client.check_version(await rt.client.health())
        rt.backend = OpenCodeBackend(rt.client)
        if mcp_port is not None and mcp_token is not None:
            policy = tool_policy or ToolPolicy()
            write_opencode_config(config.config_dir, opencode_mcp_config(mcp_port, mcp_token))
            rt.mcp_config = config.config_dir / "opencode.json"
    elif settings.opencode_bin:
        rt.note("opencode_bin is set but planner_backend is native: nothing is started")
    # 3. The task table: only with a journal to record actions in.
    if settings.task_control_enabled and rt.journal is not None and act is not None:
        rt.tasks = TaskRuntime(act=act, journal=rt.journal)
    elif settings.task_control_enabled:
        rt.note("task control is off: it needs a journal and an act path")
        settings.task_control_enabled = False
    return rt


def restricted_bridge(policy: ToolPolicy | None = None, expected_session: str | None = None) -> RestrictedBridge:
    """The MCP bridge for the model's tools, bound to this brain's session."""
    kwargs = {"expected_session": expected_session} if expected_session else {}
    return RestrictedBridge(policy, **kwargs)
