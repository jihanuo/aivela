"""R2: the loopback task-control entry (one per Aivela main process).

The OpenCode MCP child must not build its own task table or desktop lock. It
talks to this process over 127.0.0.1 with a per-run token, and every write is
executed by the one ``TaskRuntime`` that ``bootstrap`` assembled:

    MCP tool -> TaskControlClient -> TaskControlServer -> TaskRuntime.run_action
              -> session_act -> Session.call("act")

The server also serves ``observe`` and ``stop`` for the same child, keeping the
Bridge semantics (the call must name the expected Brain session) while never
touching the desktop outside the runtime's lane.

The token exists only in this process and in the child's environment. It is
never written to the repository, a log or the journal; the config file that
carries it lives in the private per-instance config directory and is removed on
exit, exactly like the brain token.
"""

from __future__ import annotations

import asyncio
import hmac
import itertools
import json
import secrets
from dataclasses import dataclass
from typing import Any

from ..tasks.actions import (
    ActionFailed,
    ActionRefused,
    ActiveWriteBindings,
    NoActiveTask,
    ResultUnknown,
    StaleRevision,
)
from .mcp import PermissionDenied

DEFAULT_HOST = "127.0.0.1"
MAX_LINES = 64


class TaskControlError(RuntimeError):
    """The entry is unreachable, malformed or failed in a way that is neither a
    refusal nor a stale version."""


@dataclass(frozen=True)
class ControlInfo:
    port: int
    token: str


class TaskControlServer:
    """One authenticated loopback entry around the real TaskRuntime."""

    def __init__(
        self,
        runtime,
        *,
        session=None,
        bindings: ActiveWriteBindings | None = None,
        expected_session: str | None = None,
        host: str = DEFAULT_HOST,
    ):
        self.runtime = runtime
        self.session = session
        self.bindings = bindings if bindings is not None else ActiveWriteBindings()
        self.expected_session = expected_session
        self.host = host
        # Per-run secret: generated here, handed to the child through its
        # environment, never logged and never persisted outside the config.
        self.token = secrets.token_urlsafe(32)
        self.port: int | None = None
        self._server: asyncio.AbstractServer | None = None
        self._handlers: set[asyncio.Task] = set()
        self._actions = itertools.count(1)
        # Diagnostic only: which ops were served, never their payload.
        self.ops: list[str] = []

    # ------------------------------------------------------------------- life
    async def start(self) -> "TaskControlServer":
        if self._server is not None:
            raise TaskControlError("the task-control entry is already started")
        self._server = await asyncio.start_server(self._on_connect, self.host, 0, limit=1 << 20)
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self

    async def stop(self) -> None:
        server, self._server = self._server, None
        self.port = None
        if server is not None:
            server.close()
            await server.wait_closed()
        # No write may still be in flight when the caller flushes the journal
        # and closes the external sessions: wait for the dispatched calls.
        handlers = [task for task in self._handlers if not task.done()]
        if handlers:
            await asyncio.gather(*handlers, return_exceptions=True)
        self._handlers.clear()

    def _on_connect(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(self._handle(reader, writer), name="aivela-task-control")
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)

    def info(self) -> ControlInfo:
        if self.port is None:
            raise TaskControlError("the task-control entry is not started")
        return ControlInfo(self.port, self.token)

    # --------------------------------------------------------------- protocol
    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        response: dict[str, Any]
        try:
            line = await asyncio.wait_for(reader.readline(), 30)
            if not line:
                return
            request = json.loads(line)
            if not isinstance(request, dict):
                raise PermissionDenied("a task-control request must be an object")
            origin = self._authenticate(request)
            op = request.get("op")
            if not isinstance(op, str) or not op:
                raise PermissionDenied("a task-control request needs an op")
            self.ops.append(op)
            if op == "health":
                value: Any = {"port": self.port, "expected_session": self.expected_session}
            elif op == "run_action":
                value = await self._run_action(origin, request)
            elif op == "observe":
                value = await self._session_call("observe")
            elif op == "stop":
                value = await self._session_call("stop")
            else:
                raise PermissionDenied(f"unknown task-control op {op!r}")
            response = {"ok": True, "value": value}
        except PermissionDenied as exc:
            response = {"ok": False, "kind": "permission", "error": str(exc)}
        except NoActiveTask as exc:
            response = {"ok": False, "kind": "no_active_task", "error": str(exc)[:200]}
        except StaleRevision as exc:
            response = {"ok": False, "kind": "stale", "error": str(exc)[:200]}
        except (ActionFailed, ResultUnknown) as exc:
            kind = "unknown" if isinstance(exc, ResultUnknown) else "failed"
            response = {"ok": False, "kind": kind, "error": str(exc)[:200]}
        except ActionRefused as exc:
            response = {"ok": False, "kind": "refused", "error": str(exc)[:200]}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            response = {"ok": False, "kind": "invalid", "error": f"{type(exc).__name__}: {exc}"[:200]}
        except Exception as exc:  # noqa: BLE001 - one bad request must not kill the entry
            response = {"ok": False, "kind": "error", "error": f"{type(exc).__name__}: {exc}"[:200]}
        finally:
            try:
                writer.write(json.dumps(response).encode() + b"\n")
                await writer.drain()
            except OSError:
                pass
            writer.close()

    def _authenticate(self, request: dict) -> str:
        presented = request.get("token")
        if not isinstance(presented, str) or not hmac.compare_digest(presented.encode(), self.token.encode()):
            raise PermissionDenied("the task-control token does not match this run")
        origin = request.get("origin")
        if self.expected_session is not None:
            if not isinstance(origin, str) or not hmac.compare_digest(origin.encode(), self.expected_session.encode()):
                raise PermissionDenied("the call does not name the expected Brain session")
            return origin
        raise PermissionDenied("this task-control entry is bound to one Brain session and refuses an unnamed call")

    async def _run_action(self, origin: str, request: dict) -> Any:
        pair = self.bindings.active(origin)
        if pair is None:
            raise NoActiveTask(f"Brain session {origin} has no active write task")
        task_id, revision = pair
        try:
            task = self.runtime.get(task_id)
        except KeyError:
            raise NoActiveTask(f"the bound task {task_id} no longer exists") from None
        if task.status != "running":
            raise ActionRefused(f"task {task_id} is {task.status}, not running")
        lines = request.get("lines")
        if (
            not isinstance(lines, list)
            or not lines
            or len(lines) > MAX_LINES
            or not all(isinstance(line, str) and line.strip() for line in lines)
        ):
            raise PermissionDenied(f"lines must be a non-empty list of at most {MAX_LINES} command strings")
        action_id = request.get("action_id")
        if not isinstance(action_id, str) or not action_id:
            action_id = f"mcp_{next(self._actions):04d}_{secrets.token_hex(6)}"
        timeout_s = request.get("timeout_s")
        if timeout_s is not None and (not isinstance(timeout_s, int | float) or timeout_s <= 0):
            raise PermissionDenied("timeout_s must be a positive number of seconds")
        # The trusted binding supplies the task and its revision; nothing the
        # model sent can name either. The tool keeps its original contract: it
        # answers with Freefall's per-line results, while the journal record
        # (with the action id) stays in this process.
        outcome = await self.runtime.run_action(
            task_id,
            revision,
            "act:mcp",
            [str(line) for line in lines],
            action_id=action_id,
            evidence={"count": len(lines)},
            timeout_s=None if timeout_s is None else float(timeout_s),
        )
        return outcome.get("result")

    async def _session_call(self, op: str) -> Any:
        if self.session is None:
            raise TaskControlError("no app session is attached to this entry")
        # Same call the strict Bridge forwards to the brain's app session; the
        # entry's token and origin check stand in for the endpoint handshake.
        return await self.session.call(op)


class TaskControlClient:
    """The MCP child's side of the entry: one short connection per call."""

    def __init__(self, host: str, port: int, token: str, origin: str, *, timeout_s: float = 30.0):
        self.host = host
        self.port = int(port)
        self.token = token
        self.origin = origin
        self.timeout_s = float(timeout_s)

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"

    async def health(self) -> Any:
        return await self._call("health")

    async def act(self, lines: list[str]) -> Any:
        return await self._call("run_action", lines=lines)

    async def observe(self) -> Any:
        return await self._call("observe")

    async def stop(self) -> Any:
        return await self._call("stop")

    async def _call(self, op: str, **payload) -> Any:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port, limit=1 << 20), self.timeout_s
            )
        except (OSError, TimeoutError) as exc:
            raise TaskControlError(f"the task-control entry at {self.address} is unreachable: {exc}") from exc
        response: Any = None
        try:
            request = {"op": op, "origin": self.origin, "token": self.token, **payload}
            writer.write(json.dumps(request).encode() + b"\n")
            await asyncio.wait_for(writer.drain(), self.timeout_s)
            line = await asyncio.wait_for(reader.readline(), self.timeout_s)
            if not line:
                raise TaskControlError("the task-control entry closed without an answer")
            response = json.loads(line)
        except OSError as exc:
            raise TaskControlError(f"the task-control entry at {self.address} dropped the call: {exc}") from exc
        except TimeoutError as exc:
            raise TaskControlError(f"the task-control entry at {self.address} did not answer in time") from exc
        except ValueError as exc:
            raise TaskControlError("the task-control entry answered with something else") from exc
        finally:
            writer.close()
        if not isinstance(response, dict):
            raise TaskControlError("the task-control entry answered with something else")
        if response.get("ok"):
            return response.get("value")
        kind = response.get("kind")
        message = str(response.get("error") or "the task-control entry refused the call")[:300]
        if kind == "permission":
            raise PermissionDenied(message)
        if kind == "no_active_task":
            raise NoActiveTask(message)
        if kind == "stale":
            raise StaleRevision(message)
        if kind == "refused":
            raise ActionRefused(message)
        if kind == "failed":
            raise ActionFailed(message)
        if kind == "unknown":
            raise ResultUnknown(message)
        raise TaskControlError(message)


__all__ = [
    "ControlInfo",
    "TaskControlClient",
    "TaskControlError",
    "TaskControlServer",
]
