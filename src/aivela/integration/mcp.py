"""Restricted MCP tools for the model that runs a task (P1).

The model may call only what this module registers, and every call is
checked again in the bridge before anything reaches the brain: a prompt is
not a permission boundary. ``freefall_observe`` and ``freefall_act`` are the
first tools; ``freefall_point`` and ``freefall_decide`` can be added by the
caller; ``freefall_run_task`` (recursive delegation) and ``freefall_set_mode``
(self-elevated permissions) are never registered and are refused if named.

The bridge is the public Freefall one in strict mode: it binds to the
current Aivela brain endpoint and its session, and never falls back to a
local Session after an authentication failure.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from freefall.mcp import Bridge, build as build_mcp

# The tools the task model may see. Anything else is refused by name.
CORE_TOOLS = ("freefall_observe", "freefall_act")
OPTIONAL_TOOLS = ("freefall_point", "freefall_decide")
# Safety-only: it reduces what the task can do, never more.
SAFETY_TOOLS = ("freefall_stop",)
NEVER = ("freefall_run_task", "freefall_set_mode", "freefall_tasks", "freefall_task_status")

# The brain operations behind the tools. Nothing else is reachable through
# this bridge, so a model cannot invent an op.
OP_ALLOWED = {
    "freefall_observe": ("observe",),
    "freefall_act": ("act",),
    "freefall_point": ("act",),
    "freefall_decide": ("decide",),
    "freefall_stop": ("stop",),
}
ACT_LINE_LIMIT = 12


class PermissionDenied(ValueError):
    """A tool or argument the task model may not use."""


@dataclass(frozen=True)
class ToolPolicy:
    """Which tools exist for this task and what each may carry."""

    tools: tuple[str, ...] = CORE_TOOLS + SAFETY_TOOLS
    allow_point: bool = False
    allow_decide: bool = False
    act_line_limit: int = ACT_LINE_LIMIT

    def registered(self) -> tuple[str, ...]:
        extra = tuple(
            t
            for t, on in (("freefall_point", self.allow_point), ("freefall_decide", self.allow_decide))
            if on
        )
        return self.tools + extra

    def validate(self, name: str, args: dict) -> None:
        """Raise PermissionDenied unless this exact call is allowed."""
        if name in NEVER:
            raise PermissionDenied(f"{name} is not available to a task: it would delegate or raise permissions")
        if name not in self.registered():
            raise PermissionDenied(f"{name} is not a registered tool for this task")
        if not isinstance(args, dict):
            raise PermissionDenied("arguments must be an object")
        if name == "freefall_observe":
            if args:
                raise PermissionDenied("freefall_observe takes no arguments")
        elif name == "freefall_act":
            lines = args.get("lines")
            if not isinstance(lines, list) or not lines:
                raise PermissionDenied("freefall_act needs lines: a non-empty list of command lines")
            if len(lines) > self.act_line_limit:
                raise PermissionDenied(f"freefall_act takes at most {self.act_line_limit} lines per call")
            for line in lines:
                if not isinstance(line, str) or not line.strip():
                    raise PermissionDenied("every line must be a non-empty command string")
                first = line.strip().split(" ", 1)[0].lower()
                if first in {"point", "decide", "run_task", "set_mode"}:
                    raise PermissionDenied(f"the line '{first}' is not allowed through freefall_act")
        elif name == "freefall_point":
            instruction = args.get("instruction")
            if not isinstance(instruction, str) or not instruction.strip():
                raise PermissionDenied("freefall_point needs an instruction")
        elif name == "freefall_decide":
            questions = args.get("questions")
            if not isinstance(questions, list) or not questions:
                raise PermissionDenied("freefall_decide needs questions")
            for q in questions:
                if not isinstance(q, dict) or not isinstance(q.get("name"), str) or not isinstance(q.get("kind"), str):
                    raise PermissionDenied("every question needs a name and a kind")
        elif name == "freefall_stop":
            if args:
                raise PermissionDenied("freefall_stop takes no arguments")


class RestrictedBridge:
    """The public Bridge, bound to the Aivela brain, with an op allowlist."""

    def __init__(self, policy: ToolPolicy | None = None, **bridge_kwargs):
        self.policy = policy or ToolPolicy()
        # Strict by construction: never a silent local Session fallback.
        self.inner = Bridge(strict=True, **bridge_kwargs)

    async def close(self) -> None:
        await self.inner.close()

    def check(self, op: str) -> None:
        """Only the ops behind the registered tools reach the brain."""
        allowed = {o for tool in self.policy.registered() for o in OP_ALLOWED.get(tool, ())}
        if op not in allowed:
            raise PermissionDenied(f"operation '{op}' is not available to a task")

    async def call(self, op: str, **args) -> Any:
        self.check(op)
        return await self.inner.call(op, **args)


def build(pipeline: RestrictedBridge, *, host: str = "127.0.0.1", port: int = 8766):
    """The MCP server with exactly the policy's tools registered. Tools the
    policy does not name are not registered at all, and the bridge refuses
    their ops even if a client sends them."""
    policy = pipeline.policy
    m = build_mcp(pipeline.inner, host, port)
    # Unregister everything the policy does not name, so the model cannot
    # even discover it; the bridge refuses the op as a second line.
    for name in list(m._tool_manager._tools.keys()):
        if name not in policy.registered():
            m.remove_tool(name)
    return m


def opencode_mcp_config(port: int, token: str, python: str = "python") -> dict:
    """The OpenCode MCP server entry that starts this restricted server."""
    if len(token) < 32 or not token.isascii() or " " in token:
        raise ValueError("the MCP token must be 32+ printable ASCII characters without spaces")
    return {
        "mcp": {
            "aivela-desktop": {
                "type": "local",
                "command": [python, "-m", "freefall.mcp"],
                "enabled": True,
                "environment": {
                    "FREEFALL_MCP_STRICT": "1",
                    "FREEFALL_MCP_TOKEN": token,
                    "FREEFALL_PORT": str(port),
                },
            }
        }
    }


def opencode_restriction_config() -> dict:
    """OpenCode's own tools and permissions, closed down: no shell, no file
    writing, no external directories, no other MCP server."""
    return {
        "tools": {
            "shell": False,
            "write": False,
            "edit": False,
            "bash": False,
            "multiedit": False,
            "webfetch": False,
            "todowrite": False,
            "todoread": False,
            "task": False,
        },
        "permission": {
            "edit": "deny",
            "bash": "deny",
            "webfetch": "deny",
            "task": False,
        },
    }


def write_opencode_config(config_dir: str | Path, mcp: dict, restriction: dict | None = None) -> Path:
    """Write the isolated ``opencode.json`` and verify it cannot reopen the
    closed permissions (no shell/write tools, no other MCP, no allow-all)."""
    restriction = restriction or opencode_restriction_config()
    merged = {**restriction, **mcp}
    assert_restricted(merged)
    path = Path(config_dir) / "opencode.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(merged, indent=2), encoding="utf-8")
    return path


def assert_restricted(cfg: dict) -> None:
    """Refuse a configuration that would give the model more than the task
    tools: a shell/write tool, an extra MCP server, an allow-all permission."""
    tools = cfg.get("tools", {})
    for name in ("shell", "bash", "write", "edit", "multiedit", "task"):
        if tools.get(name) not in (False, None):
            raise PermissionDenied(f"tool '{name}' must stay disabled")
    servers = cfg.get("mcp", {})
    if set(servers) - {"aivela-desktop"}:
        raise PermissionDenied("no other MCP server may be configured")
    if "aivela-desktop" in servers:
        env = servers["aivela-desktop"].get("environment", {})
        if env.get("FREEFALL_MCP_STRICT") != "1":
            raise PermissionDenied("the desktop MCP server must run in strict mode")
    permission = cfg.get("permission", {})
    for key in ("edit", "bash", "webfetch"):
        if permission.get(key) not in ("deny", False, None):
            raise PermissionDenied(f"permission '{key}' must stay denied")
    if permission.get("*") == "allow" or tools.get("*"):
        raise PermissionDenied("no allow-all rule")


def mcp_tool_names(server) -> list[str]:
    """The tools an MCP server actually registered (for tests and checks)."""
    return sorted(server._tool_manager._tools.keys())
