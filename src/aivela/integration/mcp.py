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
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from freefall.mcp import Bridge, build as build_mcp

from ..runtime.opencode.provider import (
    CONFIG_SCHEMA,
    CREDENTIAL_ENVS,
    opencode_provider_config,
    parse_model_id,
    validate_model_id,
    validate_provider_entry,
)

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


class TaskDispatch:
    """Where a side-effecting op goes instead of the brain Bridge (R2).

    The implementation lives in the MCP child but only talks to the loopback
    task-control entry in the Aivela main process; it holds no task table and
    no desktop lock of its own. ``act``, ``observe`` and ``stop`` keep the
    Bridge's operation names, so the tool closures and the policy are
    unchanged.
    """


class RestrictedBridge:
    """The public Bridge, bound to the Aivela brain, with an op allowlist.

    With a ``dispatch`` configured, every op that can touch the desktop
    (``act``, ``observe``, ``stop``) goes through it — in production the
    loopback task-control entry — and the brain Bridge is never reached
    directly for those ops. Without one the previous direct path is kept, so
    the R0 tests and a dispatch-less runtime behave as before.
    """

    def __init__(self, policy: ToolPolicy | None = None, *, dispatch: TaskDispatch | None = None, **bridge_kwargs):
        self.policy = policy or ToolPolicy()
        self.dispatch = dispatch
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
        if self.dispatch is not None and op in ("act", "observe", "stop"):
            if op == "act":
                return await self.dispatch.act(args.get("lines"))
            if op == "observe":
                return await self.dispatch.observe()
            return await self.dispatch.stop()
        return await self.inner.call(op, **args)


def restricted_bridge(
    policy: ToolPolicy | None = None,
    expected_session: str | None = None,
    *,
    dispatch: TaskDispatch | None = None,
) -> RestrictedBridge:
    """The MCP bridge for the model's tools, bound to this brain's session."""
    kwargs = {"expected_session": expected_session} if expected_session else {}
    return RestrictedBridge(policy, dispatch=dispatch, **kwargs)


def _enforce_policy(m, pipeline: RestrictedBridge) -> None:
    """Make the policy hold at call time, not just at discovery time.

    Two independent checks, both on the live call path: the tool must be one
    the policy names (unknown ones are removed), its arguments must satisfy
    ``ToolPolicy.validate`` (wrapping the tool callable), and the bridge
    refuses ops the registered tools do not back. The public Freefall server
    registers every tool; this is where the task's narrower set is enforced.
    """
    policy = pipeline.policy
    for name in list(m._tool_manager._tools.keys()):
        if name not in policy.registered():
            m.remove_tool(name)
            continue
        tool = m._tool_manager._tools[name]
        original = tool.fn

        async def guarded(*args, __name=name, __original=original, **kwargs):
            # The MCP SDK calls a tool with its validated keyword arguments.
            pipeline.policy.validate(__name, dict(kwargs))
            return await __original(*args, **kwargs)

        tool.fn = guarded


def build(pipeline: RestrictedBridge, *, host: str = "127.0.0.1", port: int = 8766):
    """The MCP server with exactly the policy's tools registered, every call
    checked in the restricted bridge before anything reaches the brain. Tools
    the policy does not name are not registered at all, so the model cannot
    even discover them."""
    # The bridge itself is handed to the public builder: its ``call`` runs the
    # op allowlist, so the restricted checks cannot be bypassed by registering
    # a tool and then calling the bridge underneath.
    m = build_mcp(pipeline, host, port)
    _enforce_policy(m, pipeline)
    return m


def _absolute_interpreter(python: str | None) -> str:
    """The interpreter that runs the MCP entry: the caller's absolute path, or
    this process's executable. A bare name is refused rather than resolved
    against PATH, so a different Python can never be picked by accident."""
    candidate = sys.executable if python is None else python
    path = Path(candidate)
    if not path.is_absolute():
        raise ValueError(f"the MCP interpreter must be an absolute path, not {candidate!r}")
    return str(path)


def opencode_mcp_config(
    port: int,
    token: str,
    python: str | None = None,
    expected_session: str | None = None,
    *,
    task_control: tuple[int, str] | None = None,
) -> dict:
    """The OpenCode MCP server entry that starts this restricted server.

    ``python`` is the Brain interpreter's absolute path (the bootstrap passes
    ``sys.executable`` of the running app); ``expected_session`` is the app
    session id the bridge must see in the brain's answer, when the caller
    knows it. ``task_control`` is the ``(port, token)`` of the loopback entry
    in the Aivela main process; the child writes through it instead of
    reaching the brain's act endpoint directly."""
    if len(token) < 32 or not token.isascii() or " " in token:
        raise ValueError("the MCP token must be 32+ printable ASCII characters without spaces")
    if expected_session is not None and (
        not isinstance(expected_session, str) or not expected_session.strip() or not expected_session.isascii()
    ):
        raise ValueError("expected_session must be a non-empty ASCII app session id")
    control_env: dict[str, str] = {}
    if task_control is not None:
        if (not isinstance(task_control, tuple | list) or len(task_control) != 2):
            raise ValueError("task_control must be a (port, token) pair")
        control_port, control_token = task_control
        if not isinstance(control_port, int) or not 1 <= control_port <= 65535:
            raise ValueError("the task-control port must be 1..65535")
        if not isinstance(control_token, str) or len(control_token) < 32 or not control_token.isascii() or " " in control_token:
            raise ValueError("the task-control token must be 32+ printable ASCII characters without spaces")
        control_env = {
            "AIVELA_TASK_CONTROL_PORT": str(control_port),
            "AIVELA_TASK_CONTROL_TOKEN": control_token,
        }
    environment = {
        "FREEFALL_MCP_STRICT": "1",
        "FREEFALL_MCP_TOKEN": token,
        "FREEFALL_PORT": str(port),
        # Verified on 1.19.6: OpenCode passes its whole parent environment to
        # an MCP child (model key, server password, unrelated variables); an
        # empty value in this map overrides the inherited one. Clear the model
        # credential(s) here, and the child entry scrubs them again at startup.
        **{name: "" for name in sorted(CREDENTIAL_ENVS)},
        "OPENCODE_SERVER_PASSWORD": "",
        **control_env,
    }
    if expected_session:
        environment["FREEFALL_MCP_EXPECTED_SESSION"] = expected_session
    return {
        "mcp": {
            "aivela-desktop": {
                "type": "local",
                "command": [_absolute_interpreter(python), "-m", "aivela.integration.mcp_server"],
                "enabled": True,
                "environment": environment,
            }
        }
    }


# Builtin tools the task model may never use: it reaches the desktop only
# through the restricted MCP tools. Both the tools map and the permission
# rules are closed because OpenCode 1.19.6 v2 still offers builtin tool ids
# when only "tools" is set; the permission deny is what stops execution
# (verified live: bash and read are refused when denied here).
_FORBIDDEN_TOOLS = (
    "shell",
    "bash",
    "write",
    "edit",
    "multiedit",
    "apply_patch",
    "read",
    "glob",
    "grep",
    "list",
    "webfetch",
    "websearch",
    "todowrite",
    "todoread",
    "task",
    "skill",
    "question",
)


def opencode_restriction_config() -> dict:
    """OpenCode's own tools and permissions, closed down: no shell, no file
    reading or writing, no external directories, no other MCP server."""
    return {
        "tools": {name: False for name in _FORBIDDEN_TOOLS},
        # PermissionRuleConfig wants a string rule; OpenCode 1.19.6 rejects
        # a bare false here. "deny" is also what blocks execution in v2.
        "permission": {name: "deny" for name in _FORBIDDEN_TOOLS},
    }


def _restrict_access(path: Path) -> None:
    """Best effort: this file carries a token. POSIX gets 0600; Windows drops
    the inherited permissions and leaves only the current user modify access
    (read/write/delete, so the file can still be replaced and removed on
    exit). A failure here never blocks startup; the file is removed on exit
    anyway."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if os.name != "nt":
        return
    user = os.environ.get("USERNAME")
    if not user or shutil.which("icacls") is None:
        return
    account = f"{os.environ['USERDOMAIN']}\\{user}" if os.environ.get("USERDOMAIN") else user
    try:
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{account}:M"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def write_opencode_config(
    config_dir: str | Path,
    mcp: dict,
    restriction: dict | None = None,
    *,
    provider: str | None = None,
    model: str | None = None,
) -> Path:
    """Write the isolated ``opencode.json`` and verify it cannot reopen the
    closed permissions (no shell/write tools, no other MCP, no allow-all).

    The provider/model selection comes from
    ``opencode.runtime.provider.opencode_provider_config`` (DeepSeek
    ``deepseek-flash`` by default). Merge order is provider/model, then the
    restriction, then the MCP entry, and the complete result is checked by
    ``assert_restricted``; a provider block can never override tools,
    permission or mcp.

    Written atomically and with narrowed access, because the file carries the
    brain token; a temporary left by a crashed earlier run is removed."""
    if not isinstance(mcp, dict):
        raise PermissionDenied("the MCP configuration must be an object")
    restriction = restriction or opencode_restriction_config()
    if not isinstance(restriction, dict):
        raise PermissionDenied("the restriction configuration must be an object")
    provider_cfg = opencode_provider_config(provider, model)
    merged = {"$schema": CONFIG_SCHEMA, **provider_cfg, **restriction, **mcp}
    assert_restricted(merged)
    path = Path(config_dir) / "opencode.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    def _remove(candidate: Path) -> None:
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            # A previously restricted temp file may be read-only on Windows:
            # re-grant the current user modify access, then remove it.
            _restrict_access(candidate)
            try:
                os.chmod(candidate, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
            candidate.unlink(missing_ok=True)

    for stale in path.parent.glob(path.name + ".*.tmp"):
        _remove(stale)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(merged, fh, indent=2)
        try:
            os.replace(tmp_name, path)
        except PermissionError:
            # An earlier version restricted the config read-only, which blocks
            # replacing it on Windows; repair the ACL or remove it, then retry.
            if path.exists():
                _restrict_access(path)
                try:
                    os.replace(tmp_name, path)
                except PermissionError:
                    _remove(path)
                    os.replace(tmp_name, path)
            else:
                raise
        _restrict_access(path)
    except BaseException:
        _remove(Path(tmp_name))
        raise
    return path


_ALLOWED_CONFIG_KEYS = frozenset({"$schema", "model", "small_model", "provider", "tools", "permission", "mcp"})


def assert_restricted(cfg: dict) -> None:
    """Refuse a configuration that would give the model more than the task
    tools: a shell/write tool, an extra MCP server, an allow-all permission,
    a provider block that overrides them, or a literal provider key.

    Only ``$schema``, ``model``, ``small_model``, ``provider``, ``tools``,
    ``permission`` and ``mcp`` are accepted at the top level. Provider/model
    strings are validated minimally; a catalogued provider must match its
    verified endpoint and ``{env:NAME}`` credential reference.
    """
    if not isinstance(cfg, dict):
        raise PermissionDenied("configuration must be an object")
    unknown = set(cfg) - _ALLOWED_CONFIG_KEYS
    if unknown:
        raise PermissionDenied(f"configuration keys not allowed: {sorted(unknown)}")
    if "$schema" in cfg:
        schema = cfg["$schema"]
        if not isinstance(schema, str) or not schema.strip() or not schema.startswith("https://"):
            raise PermissionDenied("$schema must be an https:// URL")
    for key in ("model", "small_model"):
        if key in cfg:
            try:
                validate_model_id(cfg[key])
            except ValueError as exc:
                raise PermissionDenied(f"{key}: {exc}") from exc
    provider_cfg = cfg.get("provider")
    if provider_cfg is not None:
        if not isinstance(provider_cfg, dict):
            raise PermissionDenied("provider must be an object")
        for provider_id, entry in provider_cfg.items():
            try:
                validate_provider_entry(provider_id, entry)
            except ValueError as exc:
                raise PermissionDenied(f"provider '{provider_id}': {exc}") from exc
        for key in ("model", "small_model"):
            if key not in cfg:
                continue
            provider_id, model_id = parse_model_id(cfg[key])
            entry = provider_cfg.get(provider_id)
            if isinstance(entry, dict) and isinstance(entry.get("models"), dict):
                if model_id not in entry["models"]:
                    raise PermissionDenied(f"{key} names an unconfigured model {model_id!r} for {provider_id!r}")
    tools = cfg.get("tools", {})
    if not isinstance(tools, dict):
        raise PermissionDenied("tools must be an object")
    for name in _FORBIDDEN_TOOLS:
        if tools.get(name) not in (False, None):
            raise PermissionDenied(f"tool '{name}' must stay disabled")
    servers = cfg.get("mcp", {})
    if not isinstance(servers, dict):
        raise PermissionDenied("mcp must be an object")
    if set(servers) - {"aivela-desktop"}:
        raise PermissionDenied("no other MCP server may be configured")
    if "aivela-desktop" in servers:
        entry = servers["aivela-desktop"]
        if not isinstance(entry, dict):
            raise PermissionDenied("the desktop MCP server entry must be an object")
        env = entry.get("environment", {})
        if not isinstance(env, dict):
            raise PermissionDenied("the desktop MCP environment must be an object")
        if env.get("FREEFALL_MCP_STRICT") != "1":
            raise PermissionDenied("the desktop MCP server must run in strict mode")
        command = entry.get("command")
        if not isinstance(command, list) or command[1:] != ["-m", "aivela.integration.mcp_server"]:
            raise PermissionDenied("the desktop MCP server must run aivela.integration.mcp_server")
        if not Path(command[0]).is_absolute():
            raise PermissionDenied("the desktop MCP interpreter must be an absolute path")
        port = env.get("FREEFALL_PORT")
        if not isinstance(port, str) or not port.isdigit() or not 1 <= int(port) <= 65535:
            raise PermissionDenied("the desktop MCP server needs the brain control port")
        token = env.get("FREEFALL_MCP_TOKEN")
        if not isinstance(token, str) or len(token) < 32 or not token.isascii() or " " in token:
            raise PermissionDenied("the desktop MCP server needs the brain token")
        for credential_env in CREDENTIAL_ENVS:
            if credential_env in env and env.get(credential_env) != "":
                raise PermissionDenied(f"the desktop MCP environment must not carry {credential_env}")
        if env.get("OPENCODE_SERVER_PASSWORD") not in (None, ""):
            raise PermissionDenied("the desktop MCP environment must not carry the OpenCode server password")
        session = env.get("FREEFALL_MCP_EXPECTED_SESSION")
        if session is not None and (not isinstance(session, str) or not session.strip() or not session.isascii()):
            raise PermissionDenied("FREEFALL_MCP_EXPECTED_SESSION must be a non-empty ASCII session id")
        has_control_port = "AIVELA_TASK_CONTROL_PORT" in env
        has_control_token = "AIVELA_TASK_CONTROL_TOKEN" in env
        if has_control_port != has_control_token:
            raise PermissionDenied("the task-control entry needs both its port and its token")
        if has_control_port:
            control_port = env.get("AIVELA_TASK_CONTROL_PORT")
            if not isinstance(control_port, str) or not control_port.isdigit() or not 1 <= int(control_port) <= 65535:
                raise PermissionDenied("AIVELA_TASK_CONTROL_PORT must be the loopback task-control port")
            control_token = env.get("AIVELA_TASK_CONTROL_TOKEN")
            if not isinstance(control_token, str) or len(control_token) < 32 or not control_token.isascii() or " " in control_token:
                raise PermissionDenied("AIVELA_TASK_CONTROL_TOKEN must be 32+ printable ASCII characters without spaces")
    permission = cfg.get("permission", {})
    if not isinstance(permission, dict):
        raise PermissionDenied("permission must be an object")
    for key in _FORBIDDEN_TOOLS:
        if permission.get(key) not in ("deny", False, None):
            raise PermissionDenied(f"permission '{key}' must stay denied")
    for key, value in permission.items():
        if value == "allow":
            raise PermissionDenied(f"permission '{key}' may not allow a tool")
    if permission.get("*") == "allow" or tools.get("*"):
        raise PermissionDenied("no allow-all rule")


def mcp_tool_names(server) -> list[str]:
    """The tools an MCP server actually registered (for tests and checks)."""
    return sorted(server._tool_manager._tools.keys())
