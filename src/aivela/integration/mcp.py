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
# V2 structured computer use (WP3): the default surface in structured mode.
# The old observe/act line tools are kept only for the compatibility mode.
STRUCTURED_TOOLS = (
    "desktop_list",
    "desktop_observe",
    "desktop_read",
    "desktop_find",
    "desktop_act",
    "desktop_verify",
    "desktop_wait",
    "desktop_subscribe",
    "desktop_batch",
    "desktop_annotate",
    "desktop_browser_open",
    # V3 Phase 1 (WB-1): closed Excel/Word content tools. No shell, no
    # arbitrary COM ProgID or method name; app/op/args are validated below.
    "desktop_office_read",
    "desktop_office_act",
    # V3 Phase 1 (WB-C): authorized visual fallback (OCR marks + click/type).
    "desktop_visual_locate",
    "desktop_visual_act",
    "desktop_visual_type",
)
STRUCTURED_TOOL_KEYS = {
    "desktop_list": frozenset(),
    "desktop_observe": frozenset({"window_id", "query", "since_revision", "cursor", "limit"}),
    "desktop_read": frozenset({"entity_id", "fields"}),
    "desktop_find": frozenset({"window_id", "role", "name", "parent", "limit"}),
    "desktop_act": frozenset(
        {"entity_id", "window_id", "action", "args", "expected_state_revision", "verify"}
    ),
    "desktop_verify": frozenset({"window_id", "expect"}),
    "desktop_wait": frozenset({"window_id", "expect", "timeout_ms"}),
    "desktop_subscribe": frozenset({"entity_id", "fields", "ttl_ms"}),
    "desktop_batch": frozenset({"actions", "stop_on_failure"}),
    "desktop_annotate": frozenset(
        {"op", "annotation_id", "entity_id", "kind", "style", "label", "follow", "ttl_ms", "response_id"}
    ),
    "desktop_browser_open": frozenset({"url"}),
    "desktop_office_read": frozenset({"app", "op", "args"}),
    "desktop_office_act": frozenset({"app", "op", "args", "expected_revision"}),
    "desktop_visual_locate": frozenset({"window_id", "query"}),
    "desktop_visual_act": frozenset({"window_id", "mark_id", "expected_capture_revision", "verify"}),
    "desktop_visual_type": frozenset(
        {"window_id", "mark_id", "expected_capture_revision", "text", "verify"}
    ),
}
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
    # V2: structured mode exposes only the desktop_* tools (plus the safety
    # stop); the legacy screenshot/line tools are not registered at all.
    structured: bool = False

    def registered(self) -> tuple[str, ...]:
        if self.structured:
            return STRUCTURED_TOOLS + SAFETY_TOOLS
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
        if name in STRUCTURED_TOOLS:
            self._validate_structured(name, args)
            return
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


    def _validate_structured(self, name: str, args: dict) -> None:
        """Fail-closed validation for the structured desktop tools.

        Unknown keys, wrong types, out-of-range limits and verbs outside the
        typed action enum are refused before anything reaches the gateway.
        Trust fields (task id, revision, scope, owner) are never accepted."""
        from freefall.computer_use.contracts import ACTIONS

        allowed = STRUCTURED_TOOL_KEYS.get(name)
        if allowed is None:
            raise PermissionDenied(f"{name} is not a structured desktop tool")
        extra = set(args) - allowed
        if extra:
            raise PermissionDenied(f"{name} does not accept: {', '.join(sorted(extra))}")

        def short(value, field):
            if value is None:
                return None
            if not isinstance(value, str) or not value.strip() or len(value) > 200:
                raise PermissionDenied(f"{field} must be a short string")
            return value

        def integer(value, field, low=None, high=None):
            if value is None:
                return None
            if isinstance(value, bool) or not isinstance(value, int):
                raise PermissionDenied(f"{field} must be an integer")
            if (low is not None and value < low) or (high is not None and value > high):
                raise PermissionDenied(f"{field} is out of range")
            return value

        if name == "desktop_observe":
            short(args.get("window_id"), "window_id")
            short(args.get("query"), "query")
            integer(args.get("since_revision"), "since_revision", 0)
            if args.get("cursor") is not None and not isinstance(args.get("cursor"), str):
                raise PermissionDenied("cursor must be a string")
            integer(args.get("limit"), "limit", 1, 200)
        elif name == "desktop_read":
            if not isinstance(args.get("entity_id"), str) or not args["entity_id"].strip():
                raise PermissionDenied("desktop_read needs entity_id")
            short(args.get("entity_id"), "entity_id")
            fields = args.get("fields")
            if fields is not None and (not isinstance(fields, list) or len(fields) > 16):
                raise PermissionDenied("fields must be a short list of field names")
        elif name == "desktop_find":
            short(args.get("window_id"), "window_id")
            short(args.get("role"), "role")
            short(args.get("name"), "name")
            short(args.get("parent"), "parent")
            integer(args.get("limit"), "limit", 1, 50)
        elif name == "desktop_act":
            action = args.get("action")
            if action not in ACTIONS:
                raise PermissionDenied(f"action must be one of {', '.join(ACTIONS)}")
            short(args.get("entity_id"), "entity_id")
            short(args.get("window_id"), "window_id")
            if args.get("entity_id") is None and args.get("window_id") is None and action != "launch":
                raise PermissionDenied("desktop_act needs entity_id or window_id")
            a = args.get("args")
            if a is not None and not isinstance(a, dict):
                raise PermissionDenied("args must be an object")
            integer(args.get("expected_state_revision"), "expected_state_revision", 0)
            v = args.get("verify")
            if v is not None and not isinstance(v, dict | list):
                raise PermissionDenied("verify must be an object or a list")
        elif name == "desktop_verify" or name == "desktop_wait":
            short(args.get("window_id"), "window_id")
            expect = args.get("expect")
            if not isinstance(expect, list) or not 1 <= len(expect) <= 8:
                raise PermissionDenied("expect must be a list of 1 to 8 predicates")
            if name == "desktop_wait":
                integer(args.get("timeout_ms"), "timeout_ms", 0, 10000)
        elif name == "desktop_subscribe":
            if not isinstance(args.get("entity_id"), str) or not args["entity_id"].strip():
                raise PermissionDenied("desktop_subscribe needs entity_id")
            short(args.get("entity_id"), "entity_id")
            fields = args.get("fields")
            if fields is not None and (not isinstance(fields, list) or len(fields) > 8):
                raise PermissionDenied("fields must be a short list of field names")
            integer(args.get("ttl_ms"), "ttl_ms", 1000, 600000)
        elif name == "desktop_annotate":
            op = args.get("op", "upsert")
            if op not in ("upsert", "remove", "clear"):
                raise PermissionDenied("annotate op must be upsert, remove or clear")
            short(args.get("annotation_id"), "annotation_id")
            short(args.get("entity_id"), "entity_id")
            kind = args.get("kind", "outline")
            if kind not in ("outline", "highlight", "pointer", "arrow", "text", "region"):
                raise PermissionDenied("annotate kind must be outline, highlight, pointer, arrow, text or region")
            style = args.get("style", "accent")
            if style not in ("accent", "info", "success", "warning", "danger"):
                raise PermissionDenied("annotate style must be accent, info, success, warning or danger")
            label = args.get("label")
            if label is not None and (not isinstance(label, str) or len(label) > 240):
                raise PermissionDenied("label must be a string of at most 240 characters")
            if "follow" in args and not isinstance(args["follow"], bool):
                raise PermissionDenied("follow must be a boolean")
            integer(args.get("ttl_ms"), "ttl_ms", 500, 8000)
            if op == "upsert" and not args.get("entity_id"):
                raise PermissionDenied("annotate upsert needs entity_id")
            if op == "remove" and not args.get("annotation_id"):
                raise PermissionDenied("annotate remove needs annotation_id")
        elif name == "desktop_browser_open":
            url = args.get("url")
            if not isinstance(url, str) or not url.strip() or len(url) > 500:
                raise PermissionDenied("desktop_browser_open needs a short url string")
        elif name in ("desktop_office_read", "desktop_office_act"):
            from freefall.computer_use.office_tools import OfficeToolError, validate_office_request

            write = name == "desktop_office_act"
            try:
                validate_office_request(args.get("app"), args.get("op"), args.get("args"), write=write)
            except OfficeToolError as exc:
                raise PermissionDenied(str(exc)) from exc
            if write:
                integer(args.get("expected_revision"), "expected_revision", 0)
        elif name == "desktop_visual_locate":
            short(args.get("window_id"), "window_id")
            query = args.get("query")
            if query is not None and (not isinstance(query, str) or len(query) > 80):
                raise PermissionDenied("query must be a string of at most 80 characters")
        elif name in ("desktop_visual_act", "desktop_visual_type"):
            if not isinstance(args.get("window_id"), str) or not args["window_id"].strip():
                raise PermissionDenied(f"{name} needs window_id")
            short(args.get("window_id"), "window_id")
            mark_id = args.get("mark_id")
            if not isinstance(mark_id, str) or not mark_id.strip() or len(mark_id) > 32:
                raise PermissionDenied(f"{name} needs a short mark_id from desktop_visual_locate")
            integer(args.get("expected_capture_revision"), "expected_capture_revision", 0, 10**9)
            if args.get("expected_capture_revision") is None:
                raise PermissionDenied(f"{name} needs expected_capture_revision")
            v = args.get("verify")
            if v is not None:
                if not isinstance(v, dict) or set(v) - {"text_contains"}:
                    raise PermissionDenied("verify must be {'text_contains': '...'} or omitted")
                text = v.get("text_contains")
                if not isinstance(text, str) or not text.strip() or len(text) > 120:
                    raise PermissionDenied("verify.text_contains must be a short non-empty string")
            if name == "desktop_visual_type":
                typed = args.get("text")
                if not isinstance(typed, str) or not typed or len(typed) > 200:
                    raise PermissionDenied("desktop_visual_type needs text of 1 to 200 characters")
                if any(ord(ch) < 32 or ord(ch) == 127 for ch in typed):
                    raise PermissionDenied("desktop_visual_type text must not contain control characters")
        elif name == "desktop_batch":
            actions = args.get("actions")
            if not isinstance(actions, list) or not 1 <= len(actions) <= 8:
                raise PermissionDenied("actions must be a list of 1 to 8 actions")
            for item in actions:
                if not isinstance(item, dict):
                    raise PermissionDenied("every batch item must be an object")
                if item.get("action") not in ACTIONS:
                    raise PermissionDenied("every batch item needs a typed action")
                if set(item) - {"id", "entity_id", "target", "window_id", "action", "args", "expect", "verify", "requires", "expected_state_revision"}:
                    raise PermissionDenied("unknown key in a batch item")
            if "stop_on_failure" in args and not isinstance(args["stop_on_failure"], bool):
                raise PermissionDenied("stop_on_failure must be a boolean")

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

    async def desktop_call(self, tool: str, args: dict | None = None) -> Any:
        """One structured desktop tool call, forwarded to the task-control
        entry. Only registered structured tools of a structured policy pass."""
        if not self.policy.structured or tool not in STRUCTURED_TOOLS:
            raise PermissionDenied(f"{tool} is not a structured desktop tool for this task")
        payload = dict(args) if isinstance(args, dict) else {}
        self.policy.validate(tool, payload)
        dispatch = self.dispatch
        if dispatch is None or not hasattr(dispatch, "desktop_call"):
            raise PermissionDenied("structured desktop tools need the task-control entry")
        return await dispatch.desktop_call(tool, payload)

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


async def _structured_call(pipeline: RestrictedBridge, tool: str, args: dict) -> dict:
    """Run one structured tool through the bridge; transport failures become
    a bounded, model-readable status instead of an MCP exception."""
    try:
        result = await pipeline.desktop_call(tool, args)
    except PermissionDenied:
        raise
    except Exception as exc:  # noqa: BLE001 - TaskControlError / ActionRefused etc.
        return {"status": "refused", "reason": f"{type(exc).__name__}: {exc}"[:200]}
    if isinstance(result, dict):
        return result
    return {"status": "ok", "value": result}


def _register_structured_tools(m, pipeline: RestrictedBridge) -> None:
    """Register the V2 structured desktop tools on the MCP server.

    The functions carry explicit signatures/docs so the MCP schema the model
    sees matches the tool the gateway actually validates."""

    async def desktop_list() -> dict:
        """List the authorized apps and windows with opaque window ids and their available operations. Read this first."""
        return await _structured_call(pipeline, "desktop_list", {})

    async def desktop_observe(
        window_id: str | None = None,
        query: str | None = None,
        since_revision: int | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> dict:
        """Read the structured state of one authorized window (JSON only: no screenshot). Returns controls with entity_id, role, name, enabled, value and available_actions, plus the state_revision to pass to desktop_act."""
        args = {k: v for k, v in {
            "window_id": window_id, "query": query, "since_revision": since_revision,
            "cursor": cursor, "limit": limit,
        }.items() if v is not None}
        return await _structured_call(pipeline, "desktop_observe", args)

    async def desktop_read(entity_id: str, fields: list[str] | None = None) -> dict:
        """Read the authorized fields of one entity (for example its value) from the current structured state."""
        args = {"entity_id": entity_id}
        if fields is not None:
            args["fields"] = fields
        return await _structured_call(pipeline, "desktop_read", args)

    async def desktop_find(
        window_id: str,
        role: str | None = None,
        name: str | None = None,
        parent: str | None = None,
        limit: int | None = None,
    ) -> dict:
        """Find candidate entities in a window by role, name or parent path. More than one candidate means ambiguous: never guess, narrow the query."""
        args = {k: v for k, v in {
            "window_id": window_id, "role": role, "name": name, "parent": parent, "limit": limit,
        }.items() if v is not None}
        return await _structured_call(pipeline, "desktop_find", args)

    async def desktop_act(
        action: str,
        entity_id: str | None = None,
        window_id: str | None = None,
        args: dict | None = None,
        expected_state_revision: int | None = None,
        verify: dict | None = None,
    ) -> dict:
        """Perform one typed action on an entity (invoke, set_value, type_text, select, toggle, expand) or window (press_key, hotkey, scroll, launch). Pass expected_state_revision from the observe it is based on and a verify spec (for example {"field":"value","equals":"..."}) to get a verified result; without verify the result is only executed_unverified."""
        payload = {"action": action}
        for key, value in (
            ("entity_id", entity_id), ("window_id", window_id), ("args", args),
            ("expected_state_revision", expected_state_revision), ("verify", verify),
        ):
            if value is not None:
                payload[key] = value
        return await _structured_call(pipeline, "desktop_act", payload)

    async def desktop_verify(window_id: str, expect: list[dict]) -> dict:
        """Verify predicates against a fresh read of one window (satisfied, unsatisfied or unknown)."""
        return await _structured_call(pipeline, "desktop_verify", {"window_id": window_id, "expect": expect})

    async def desktop_wait(window_id: str, expect: list[dict], timeout_ms: int | None = None) -> dict:
        """Wait (bounded, non-blocking) until the predicates hold on a fresh read, then return satisfied or timeout."""
        args = {"window_id": window_id, "expect": expect}
        if timeout_ms is not None:
            args["timeout_ms"] = timeout_ms
        return await _structured_call(pipeline, "desktop_wait", args)

    async def desktop_subscribe(
        entity_id: str, fields: list[str] | None = None, ttl_ms: int | None = None
    ) -> dict:
        """Subscribe to one entity so its state is kept up to date for the task (bounded TTL)."""
        args = {"entity_id": entity_id}
        if fields is not None:
            args["fields"] = fields
        if ttl_ms is not None:
            args["ttl_ms"] = ttl_ms
        return await _structured_call(pipeline, "desktop_subscribe", args)

    async def desktop_browser_open(url: str) -> dict:
        """Open a localhost/127.0.0.1 test page in the managed, isolated browser profile (never your personal browser). After it opens, use desktop_list and desktop_observe on the Managed Browser window; form fields are set_value/click entities and submit buttons ask for confirmation."""
        return await _structured_call(pipeline, "desktop_browser_open", {"url": url})

    async def desktop_batch(actions: list[dict], stop_on_failure: bool | None = None) -> dict:
        """Run up to 8 verified typed actions in order. Each item needs a typed action and expect; optional requires are checked before the step; stop_on_failure (default true) stops at the first failure or confirmation need."""
        args = {"actions": actions}
        if stop_on_failure is not None:
            args["stop_on_failure"] = stop_on_failure
        return await _structured_call(pipeline, "desktop_batch", args)

    async def desktop_annotate(
        op: str = "upsert",
        entity_id: str | None = None,
        annotation_id: str | None = None,
        kind: str = "outline",
        style: str = "accent",
        label: str | None = None,
        follow: bool | None = None,
        ttl_ms: int | None = None,
    ) -> dict:
        """Show a short plain-text annotation on an authorized real entity (outline, highlight, pointer, arrow, text or region) so the user can see where you mean. Pass the entity_id from observe; the system derives its position and follows it when follow=true. This is guidance only, never a confirmation and never an action."""
        args = {k: v for k, v in {
            "op": op, "entity_id": entity_id, "annotation_id": annotation_id, "kind": kind,
            "style": style, "label": label, "follow": follow, "ttl_ms": ttl_ms,
        }.items() if v is not None}
        return await _structured_call(pipeline, "desktop_annotate", args)

    async def desktop_office_read(app: str, op: str, args: dict | None = None) -> dict:
        """Read the active Excel or Word document through a closed content API. Excel: summary, read_selection, read_range {sheet, address}; Word: read_document {limit_paragraphs, include_tables}, read_selection. Returns values AND formulas, headings/paragraphs/tables and the document revision to pass to desktop_office_act. Never starts Office; requires the document to already be open."""
        payload: dict = {"app": app, "op": op}
        if args is not None:
            payload["args"] = args
        return await _structured_call(pipeline, "desktop_office_read", payload)

    async def desktop_office_act(
        app: str,
        op: str,
        args: dict | None = None,
        expected_revision: int | None = None,
    ) -> dict:
        """Edit the active Excel or Word document through a closed content API. Excel: write_range {sheet, address, values, formulas}, save, save_as {path}; Word: replace_paragraph {index, text}, insert_table {rows, cols, after_paragraph}, save, save_as {path}. Pass expected_revision from desktop_office_read; save/save_as ask the user for confirmation. The result is read back and verified; Aivela never closes your Office app."""
        payload: dict = {"app": app, "op": op}
        if args is not None:
            payload["args"] = args
        if expected_revision is not None:
            payload["expected_revision"] = expected_revision
        return await _structured_call(pipeline, "desktop_office_act", payload)

    async def desktop_visual_locate(window_id: str | None = None, query: str | None = None) -> dict:
        """Authorized visual fallback (only when enabled in settings): capture this window's region locally, run local OCR, and return numbered Set-of-Marks plus fused structured/visual candidates and the capture_revision. Never returns raw pixels; sensitive field text is redacted. Use only when structured observation cannot locate a text-bearing custom-drawn control."""
        payload: dict = {}
        if window_id is not None:
            payload["window_id"] = window_id
        if query is not None:
            payload["query"] = query
        return await _structured_call(pipeline, "desktop_visual_locate", payload)

    async def desktop_visual_act(
        window_id: str,
        mark_id: str,
        expected_capture_revision: int,
        verify: dict | None = None,
    ) -> dict:
        """Click one visual mark from desktop_visual_locate through the trusted write path (journal, dispatch fence, hit-test verified click). Pass expected_capture_revision from locate; optional verify {'text_contains': '...'} reads the window again with local OCR to confirm the screen changed. Sensitive targets are refused pending confirmation; never claim success without a verified result."""
        payload: dict = {
            "window_id": window_id,
            "mark_id": mark_id,
            "expected_capture_revision": expected_capture_revision,
        }
        if verify is not None:
            payload["verify"] = verify
        return await _structured_call(pipeline, "desktop_visual_act", payload)

    async def desktop_visual_type(
        window_id: str,
        mark_id: str,
        expected_capture_revision: int,
        text: str,
        verify: dict | None = None,
    ) -> dict:
        """Focus one visual mark from desktop_visual_locate and type Unicode text into it (1-200 characters, no control characters/newlines). Goes through the trusted write path (journal metadata only, dispatch fence, hit-test focus click, Unicode input) and optional verify {'text_contains': '...'} reads the window again with local OCR. Sensitive targets are refused pending confirmation; never type passwords/payment/verification-code fields."""
        payload: dict = {
            "window_id": window_id,
            "mark_id": mark_id,
            "expected_capture_revision": expected_capture_revision,
            "text": text,
        }
        if verify is not None:
            payload["verify"] = verify
        return await _structured_call(pipeline, "desktop_visual_type", payload)

    for fn in (
        desktop_list, desktop_observe, desktop_read, desktop_find, desktop_act,
        desktop_verify, desktop_wait, desktop_subscribe, desktop_batch, desktop_annotate,
        desktop_browser_open, desktop_office_read, desktop_office_act,
        desktop_visual_locate, desktop_visual_act, desktop_visual_type,
    ):
        m.add_tool(fn)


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
    if pipeline.policy.structured:
        _register_structured_tools(m, pipeline)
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
    computer_use: str | None = None,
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
    if computer_use not in (None, "legacy", "structured"):
        raise ValueError("computer_use must be 'structured' or 'legacy'")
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
        **({"AIVELA_COMPUTER_USE": "structured"} if computer_use == "structured" else {}),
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
        if "AIVELA_COMPUTER_USE" in env and env.get("AIVELA_COMPUTER_USE") not in ("structured", "legacy"):
            raise PermissionDenied("AIVELA_COMPUTER_USE must be 'structured' or 'legacy'")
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
