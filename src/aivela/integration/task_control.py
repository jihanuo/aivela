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
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from ..tasks.actions import (
    ActionFailed,
    ActionRefused,
    ActiveWriteBindings,
    NoActiveTask,
    ResultUnknown,
    StaleRevision,
    split_task_origin,
)
from ..tasks.controller import PAUSED, PAUSING, TERMINAL, UPDATING
from ..tasks.recovery import EXECUTE, SKIP, Recovery
from freefall.events import EventStream
from freefall.redact import redact_provider_text
from .command_receipts import CommandReceipts
from .follow import EntityFollow
from .mcp import PermissionDenied

DEFAULT_HOST = "127.0.0.1"
MAX_LINES = 64

# UI v1.2 (contract sections 11-12): the read/control surface the desktop
# client polls. Additive ops next to health/run_action/observe/stop.
CONTROL_OPS = ("pause", "resume", "update", "cancel", "stop_speaking")
FOLLOW_OPS = ("subscribe", "unsubscribe", "resolve")
QUEUE_OPS = ("queue_remove", "queue_resume", "queue_clear")
UI_OPS = CONTROL_OPS + QUEUE_OPS + ("capabilities", "status", "watch") + FOLLOW_OPS
EVENT_OPS = ("events_snapshot", "events_since")
# V2 structured computer use (WP3): the model's structured desktop tools go
# through this trusted entry; the task binding is taken from the authenticated
# origin, never from the request.
DESKTOP_OPS = (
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
    # V3 Phase 1 (WB-1): closed Excel/Word content tools through the gateway.
    "desktop_office_read",
    "desktop_office_act",
    # V3 Phase 1 (WB-C): authorized visual fallback (OCR marks + click/type).
    "desktop_visual_locate",
    "desktop_visual_act",
    "desktop_visual_type",
)
# Bounded: a client that stops polling must not make this grow without end.
WATCH_MAX = 64
# Ops that change task state and therefore require the caller's revision.
REVISION_OPS = ("pause", "resume", "update", "cancel")
# The shape of one follow entry carried by watch.
FOLLOW_WATCH_FIELDS = (
    "annotation_id",
    "task_id",
    "status",
    "rect",
    "label",
    "desktop_revision",
    "space",
    "window",
    "reason",
)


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
        controller=None,
        desktop_state=None,
        follow: EntityFollow | None = None,
        recovery: Recovery | None = None,
        computer_use=None,
        events: EventStream | None = None,
        allow_task_origins: bool = False,
    ):
        self.runtime = runtime
        # V3 unified event stream (in-memory, sequenced) exposed to trusted
        # callers via events_snapshot/events_since; presentation/watch remain
        # backward compatible.
        self.events = events if events is not None else EventStream(expected_session or "aivela-task-control")
        self.session = session
        self.bindings = bindings if bindings is not None else ActiveWriteBindings()
        self.expected_session = expected_session
        # Off by default: the entry accepts only the exact Brain session id.
        # When on, it also accepts make_task_origin(expected, token) so two
        # concurrent tasks of one Brain session each resolve their own exact
        # binding; the bare Brain session still resolves no scoped binding.
        self.allow_task_origins = bool(allow_task_origins)
        self.host = host
        # UI v1.2: the objects the read/control ops act on. They are attached
        # optionally so the previous assembly (and its tests) is unchanged.
        self.controller = controller
        self.desktop_state = desktop_state
        self.recovery = recovery
        # V2: the structured computer-use gateway (freefall.computer_use).
        self.computer_use = computer_use
        # Follow is bound only when a desktop state was passed: without one
        # there is nothing to resolve.
        explicit_follow = follow is not None
        self.follow = follow if follow is not None else (EntityFollow(desktop_state) if desktop_state is not None else None)
        self._follow_auto = not explicit_follow and self.follow is not None
        # Per-run secret: generated here, handed to the child through its
        # environment, never logged and never persisted outside the config.
        self.token = secrets.token_urlsafe(32)
        self.port: int | None = None
        self._server: asyncio.AbstractServer | None = None
        self._handlers: set[asyncio.Task] = set()
        self._actions = itertools.count(1)
        # Diagnostic only: which ops were served, never their payload.
        self.ops: list[str] = []
        # UI v1.2 state: one counter that moves on every control op, the
        # bounded watch list behind it, and the window each pause was taken
        # on (resume compares against it; the caller cannot name one).
        self.receipts = CommandReceipts()
        self._terminal_views: dict[str, dict] = {}
        self.queue_view = None
        self.queue_command = None
        self.hold_queue = None
        self.voice_turns = None
        self._held_targets = {}
        self._pending_control: set[str] = set()
        self._seq = 0
        self._watch: deque = deque(maxlen=WATCH_MAX)
        self._pause_window: dict[str, str] = {}
        # Structured (V2) pause state: the model window a pause was taken on.
        self._pause_window_model: dict[str, str] = {}
        # Incremental watch state: the last follow resolution per annotation
        # and the last desktop fingerprint; changes become bounded events.
        self._follow_state: dict[str, dict] = {}
        self._desktop_last = self._desktop_fingerprint()
        # V2 presentation/state cursors (events since last watch call).
        self._cu_presentation_seq = 0
        self._cu_desktop_rev = None
        self._cu_scope_gen = None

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

    def attach(self, *, controller=None, desktop_state=None, recovery: Recovery | None = None, computer_use=None) -> None:
        """Hand the entry the objects that exist later than its start.

        ``bootstrap`` starts this entry before the controller is assembled
        (the child may connect at once), so the controller, recovery and
        desktop state are attached once they exist. A desktop state passed
        here also binds the follow ops when none was given at construction.
        """
        if controller is not None:
            self.controller = controller
        if recovery is not None:
            self.recovery = recovery
        if computer_use is not None:
            changed_cu = self.computer_use is not computer_use
            self.computer_use = computer_use
            if changed_cu:
                try:
                    self._cu_presentation_seq = self.computer_use.presentation.latest_seq()
                    self._cu_desktop_rev = int(getattr(self.computer_use.env, "desktop_revision", 0) or 0)
                    self._cu_scope_gen = int(getattr(self.computer_use.env, "scope_generation", 0) or 0)
                except Exception:  # noqa: BLE001
                    self._cu_presentation_seq = 0
        if desktop_state is not None:
            changed = self.desktop_state is not desktop_state
            self.desktop_state = desktop_state
            if changed and (self.follow is None or self._follow_auto):
                self.follow = EntityFollow(desktop_state)
                self._follow_auto = True
            if changed and self._desktop_last is None:
                self._desktop_last = self._desktop_fingerprint()

    # --------------------------------------------------------------- protocol
    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        response: dict[str, Any] | None = None
        request: Any = None
        # One id per UI answer; a caller-supplied string is passed through.
        request_id: str | None = None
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
            if op in UI_OPS:
                request_id = self._request_id(request)
            if op == "health":
                value: Any = {"port": self.port, "expected_session": self.expected_session}
            elif op == "run_action":
                value = await self._run_action(origin, request)
            elif op == "observe":
                value = await self._session_call("observe")
            elif op == "stop":
                value = await self._session_call("stop")
            elif op == "capabilities":
                value = self._capabilities()
            elif op == "status":
                value = self._status(origin, request)
            elif op in CONTROL_OPS + QUEUE_OPS:
                if origin != self.expected_session:
                    raise PermissionDenied("task-scoped origins cannot control the owner session")
                value = await self._control(op, request, request_id)
            elif op == "watch":
                value = self._watch_since(request)
            elif op == "events_snapshot":
                value = self.events.snapshot()
            elif op == "events_since":
                since = request.get("since", 0)
                if not isinstance(since, int) or isinstance(since, bool) or since < 0:
                    raise ValueError("since must be a non-negative integer")
                value = self.events.consume(since)
            elif op in FOLLOW_OPS:
                value = self._follow_op(op, request)
            elif op in DESKTOP_OPS:
                value = await self._desktop_op(origin, op, request)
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
            if response is None:
                writer.close()
                return
            if not response.get("ok"):
                # A refusal still names the call it refused.
                if request_id is not None:
                    response["request_id"] = request_id
                if isinstance(request, dict):
                    named = request.get("task_id")
                    if isinstance(named, str) and named:
                        response["task_id"] = named
            try:
                writer.write(json.dumps(response).encode() + b"\n")
                await writer.drain()
            except OSError:
                pass
            writer.close()

    @staticmethod
    def _request_id(request: dict) -> str:
        """The caller's id when it sent one (an opaque passthrough string),
        else a fresh one. It is never used as an authority for anything."""
        provided = request.get("request_id")
        if isinstance(provided, str) and provided.strip():
            return provided.strip()[:200]
        return secrets.token_hex(6)

    def _authenticate(self, request: dict) -> str:
        presented = request.get("token")
        if not isinstance(presented, str) or not hmac.compare_digest(presented.encode(), self.token.encode()):
            raise PermissionDenied("the task-control token does not match this run")
        origin = request.get("origin")
        if self.expected_session is None:
            raise PermissionDenied("this task-control entry is bound to one Brain session and refuses an unnamed call")
        if not isinstance(origin, str) or not origin:
            raise PermissionDenied("the call does not name the expected Brain session")
        if hmac.compare_digest(origin.encode(), self.expected_session.encode()):
            return origin
        if not self.allow_task_origins:
            raise PermissionDenied("the call does not name the expected Brain session")
        try:
            base, task_session = split_task_origin(origin, self.expected_session)
        except ValueError:
            raise PermissionDenied("the call does not name the expected Brain session") from None
        if base != self.expected_session or task_session is None:
            raise PermissionDenied("the call does not name the expected Brain session")
        return origin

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
        result = await self.session.call(op)
        if op == "observe" and isinstance(result, dict):
            # Attach the model-visible structured desktop summary (authorized
            # controls with their #n / entity_id and table-space rects) to the
            # observation so the task model can act by element instead of
            # guessing pixels. No pixels or secret values are added here.
            result = dict(result)
            desktop = self.desktop_state
            if desktop is not None:
                try:
                    from ..desktop_state.context import summary_for_model

                    result["desktop_state"] = summary_for_model(desktop)
                except Exception:  # noqa: BLE001 - never break observe
                    result["desktop_state"] = {"status": "unavailable"}
            else:
                result["desktop_state"] = {"status": "unavailable"}
        return result

    # ------------------------------------------------------ UI v1.2 (section 11)
    def writer_in_flight(self, task_id):
        if getattr(self.runtime, "active_writer", None) == task_id:
            return True
        check = getattr(self.computer_use, "writer_in_flight", None)
        try:
            return bool(check(task_id)) if callable(check) else False
        except Exception:
            return True

    def capture_target(self):
        capture = getattr(self.computer_use, "capture_target", None)
        try:
            return capture() if callable(capture) else None
        except Exception:
            return None

    def matches_target(self, anchor):
        try:
            return anchor is not None and self.computer_use.target_matches(anchor) is True
        except Exception:
            return False

    def freeze_input(self, task_id, reason):
        """Local revocation only. No driver/network awaits before the hold acknowledgement."""
        state = self.controller.states[task_id]
        previous = state.status
        if task_id not in self._held_targets:
            self._remember_window(task_id)
            self._held_targets[task_id] = self.capture_target()
        epoch = self.controller.hold(task_id, reason)
        if self.writer_in_flight(task_id):
            state.pause_reasons.add("unverified_write")
        if self.computer_use is not None:
            try:
                self.computer_use.cancel_task_confirmations(task_id)
            except Exception:
                state.pause_reasons.add("review")
        self._record(reason, task_id, state, previous)
        return epoch

    def target_revalidated(self, task_id):
        if self.writer_in_flight(task_id):
            return False
        anchor = self._held_targets.get(task_id)
        if anchor is not None:
            return self.matches_target(anchor)
        if task_id in self._held_targets and callable(getattr(self.computer_use, "capture_target", None)):
            return getattr(self.session, "mode", None) in ("guide", "dry-run")
        return True

    async def refresh_held_target(self, task_id):
        """Refresh only a previously bound target. Never pick another visible window."""
        anchor = self._held_targets.get(task_id)
        gateway = self.computer_use
        if not anchor or not callable(getattr(gateway, "observe", None)):
            return self.target_revalidated(task_id)
        from freefall.computer_use.gateway import TaskContext

        binding = self.bindings.binding_for_task(task_id)
        state = self.controller.states[task_id]
        if not binding or state.status in TERMINAL:
            return False
        ctx = TaskContext(task_id=task_id, task_revision=state.revision, origin=binding.origin,
                          attempt_id=binding.attempt_id, scope_generation=binding.scope_generation)
        try:
            await gateway.observe(ctx, window_id=anchor[0], limit=1)
        except Exception:
            return False
        return self.matches_target(anchor) and not self.writer_in_flight(task_id)

    def _capabilities(self) -> dict:
        """What is actually available with the attached objects: a control
        whose controller is missing is false, not a button that fails later."""
        control = self.controller is not None
        holds = control and self.voice_turns is not None and (
            self.computer_use is None or callable(getattr(self.computer_use, "writer_in_flight", None))
        )
        anchor = holds and self.matches_target(self.capture_target())
        return {
            "bound_ptt_v1": holds,
            "write_hold_v1": holds,
            "context_anchor_v1": anchor,
            "live_steer_v1": anchor and self.voice_turns.live_ready(),
            "bound_live_available": bool(anchor and hasattr(self.voice_turns, "start_bound")
                                         and callable(self.voice_turns.router.slot.holder.get("live_capture_factory"))),
            "command_receipts_v1": control,
            "explicit_enqueue_v1": control and callable(self.queue_command),
            "queue_control_v1": control and callable(self.queue_command),
            "pause": control,
            "resume": control,
            "revise": control,
            "cancel": control,
            "stop_speaking": control,
            "target_tracking": self.desktop_state is not None,
            "follow": self.follow is not None,
            "computer_use": self.computer_use is not None,
        }

    def _task_view(self, task_id: str, state) -> dict:
        """One task in the section 11.1 shape. Counts come from the journal
        through ``TaskController.progress``, never from the model; ``title``
        is carried only when the controller state has a trusted field."""
        progress: dict = {}
        if self.controller is not None:
            try:
                progress = self.controller.progress(task_id)
            except KeyError:
                progress = {}
        expected = state.constraints.get("count") if isinstance(state.constraints, dict) else None
        app = getattr(self.session, "target_app", None) if self.session is not None else None
        mode = getattr(self.session, "mode", None) if self.session is not None else None
        if getattr(state, "input_mode", None) is not None:
            mode, app = state.input_mode, state.input_app

        def display(name, limit):
            text = str(getattr(state, name, "") or "")
            return " ".join(redact_provider_text(text, extra=(self.token,)).split())[:limit] if text else ""

        return {
            "id": task_id,
            "pause_reasons": sorted(getattr(state, "pause_reasons", ())),
            "execution_epoch": getattr(state, "execution_epoch", 0),
            "dispatch_blocked": state.status != "running" or bool(getattr(state, "pause_reasons", ())),
            "writer_in_flight": self.writer_in_flight(task_id),
            "origin": "user" if getattr(state, "input_origin", None) == "user" else "model",
            "revision": int(state.revision),
            "phase": state.status,
            "title": display("title", 120),
            "verified_count": int(progress.get("verified") or 0),
            "total": expected if isinstance(expected, int) and not isinstance(expected, bool) else None,
            "app": app.strip() if isinstance(app, str) and app.strip() else None,
            "mode": mode.strip() if isinstance(mode, str) and mode.strip() else None,
            "started_at": float(getattr(state, "created_at", 0.0) or 0.0),
            "updated_at": float(getattr(state, "updated_at", 0.0) or 0.0),
            "finished_at": (
                float(state.finished_at) if getattr(state, "finished_at", None) is not None else None
            ),
            "last_error": display("last_error", 200),
            "result_summary": display("result_summary", 400),
        }

    def _history(self) -> list[dict]:
        """Include tasks that completed between polls, without re-reading 30 journals per poll."""
        if self.controller is None:
            return []
        recent = sorted(
            ((tid, state) for tid, state in self.controller.states.items() if state.status in TERMINAL),
            key=lambda pair: getattr(pair[1], "finished_at", None) or 0,
        )[-30:]
        views = {}
        for tid, state in recent:
            row = self._terminal_views.get(tid)
            if row is None or row["phase"] != state.status or row["revision"] != state.revision:
                row = self._task_view(tid, state)
            views[tid] = row
        self._terminal_views = views
        return [dict(row) for row in views.values()]

    def _steps_for(self, task_id: str) -> list[dict]:
        """Bounded journal actions for the task run view (read-only)."""
        controller = self.controller
        journal = getattr(controller, "journal", None) if controller is not None else None
        if journal is None:
            return []
        try:
            rows = journal.actions(task_id)
        except Exception:  # noqa: BLE001 - a broken journal must not break status
            return []
        out: list[dict] = []
        for row in rows[-20:]:
            if not isinstance(row, dict):
                continue
            out.append(
                {
                    "action_id": row.get("action_id"),
                    "operation": row.get("operation"),
                    "status": row.get("status"),
                    "revision": int(row.get("revision") or 0),
                    "evidence": row.get("evidence"),
                    "updated_at": float(row.get("updated_at") or 0.0),
                }
            )
        return out

    def _task_for(self, origin: str, request: dict) -> str | None:
        """Which task status is about: the one named, else the origin's bound
        write task, else the newest task that is still alive (or the newest)."""
        named = request.get("task_id")
        if isinstance(named, str) and named.strip():
            return named.strip()
        pair = self.bindings.active(origin)
        if pair is not None:
            return pair[0]
        if self.controller is None or not self.controller.states:
            return None
        states = self.controller.states
        for task_id in reversed(list(states)):
            if states[task_id].status not in TERMINAL:
                return task_id
        return next(reversed(list(states)), None)

    def _status(self, origin: str, request: dict) -> dict:
        task = None
        if self.controller is not None:
            task_id = self._task_for(origin, request)
            state = self.controller.states.get(task_id) if task_id is not None else None
            if state is not None:
                task = self._task_view(task_id, state)
        desktop = self.desktop_state
        current = desktop.current() if desktop is not None else {"status": "unavailable"}
        authorized = bool(desktop.authorized) if desktop is not None else False
        window = current.get("window_id") if authorized else None
        view = {
            "authorized": authorized,
            "window": window,
            "revision": int(current.get("revision") or 0) if authorized else 0,
            "attached": desktop is not None,
        }
        steps = self._steps_for(task["id"]) if task is not None else []
        if self.controller is not None:
            self.receipts.resolve(self.controller.states)
        queue, paused = self.queue_view() if self.queue_view else ([], False)
        value: dict[str, Any] = {
            "seq": self._seq,
            "capabilities": self._capabilities(),
            "queue": queue,
            "queue_paused": paused,
            "command_receipts": self.receipts.snapshot(),
            "turn": self.voice_turns.snapshot() if self.voice_turns else None,
            "history": self._history(),
            "task": task,
            "steps": steps,
            "desktop": view,
        }
        if self.computer_use is not None:
            try:
                value["computer_use"] = {
                    "enabled": True,
                    "desktop_revision": int(getattr(self.computer_use.env, "desktop_revision", 0) or 0),
                    "scope_generation": int(getattr(self.computer_use.env, "scope_generation", 0) or 0),
                    "windows": self.computer_use.env.window_index(),
                }
            except Exception:  # noqa: BLE001
                value["computer_use"] = {"enabled": True}
        if self.recovery is not None:
            try:
                unfinished = self.recovery.unfinished()
                value["recovery"] = {
                    "unfinished": [
                        {
                            "task_id": entry.get("task_id"),
                            "actions": [
                                {k: a.get(k) for k in ("action_id", "operation", "status")}
                                for a in entry.get("actions", [])
                            ],
                        }
                        for entry in unfinished
                    ],
                    "options": ["verify", "resume", "discard"],
                }
            except Exception:  # noqa: BLE001
                pass
        if not authorized:
            return value
        # The target is only described while a target is actually authorized:
        # a revoked window has no label and no rect, never a stale one.
        rect = None
        valid = False
        entry = None
        if self.follow is not None and task is not None:
            for candidate in self.follow.resolve_task(task["id"], force=True):
                if candidate.get("status") == "upsert":
                    entry = candidate
                    rect = candidate.get("rect")
                    valid = True
                    break
        annotation_id = entry.get("annotation_id") if isinstance(entry, dict) else None
        label = None
        if isinstance(entry, dict):
            raw = entry.get("label")
            if isinstance(raw, str) and raw.strip() and not raw.strip().startswith("target_app:"):
                label = raw.strip()
        if not label:
            app = getattr(self.session, "target_app", None) if self.session is not None else None
            label = app.strip() if isinstance(app, str) and app.strip() else "Target window"
        entity_id = None
        if isinstance(annotation_id, str) and self.follow is not None:
            sub = self.follow.subscriptions.get(annotation_id)
            if isinstance(sub, dict) and isinstance(sub.get("entity_id"), str):
                entity_id = sub["entity_id"]
        value["target"] = {
            "label": label,
            "rect": rect,
            "valid": valid,
            "space": "table",
            "window": window,
            "annotation_id": annotation_id if isinstance(annotation_id, str) else None,
            "entity_id": entity_id,
        }
        return value

    async def _control(self, op: str, request: dict, request_id: str | None) -> dict:
        cid = request.get("command_id")
        if cid is None and op in QUEUE_OPS:
            cid = request_id
        if cid is None and request_id and op in REVISION_OPS:
            cid = request_id
        if cid is not None:
            # Never fingerprint authentication fields or the transport ID.
            payload = {k: v for k, v in request.items() if k not in
                       ("token", "origin", "request_id", "command_id", "op")}
            self.receipts.resolve(self.controller.states if self.controller else {})
            old = self.receipts.begin(cid, "revise" if op == "update" else op, payload)
            if old is not None:
                return {**old, "request_id": request_id, "accepted": old["outcome"] not in
                        ("rejected", "superseded", "unknown")}
        task_id = request.get("task_id")
        exclusive = op in ("pause", "resume", "update") and isinstance(task_id, str)
        acquired = False
        try:
            if op in QUEUE_OPS:
                if not callable(self.queue_command):
                    raise ActionRefused("queue control unavailable")
                result = self.queue_command(op, request.get("queue_id"))
                if cid is not None:
                    result.update(self.receipts.set(cid, "applied", queue_id=result.get("queue_id")))
                return {**result, "accepted": True, "request_id": request_id}
            # One ordinary mutation at a time. Cancel and emergency Stop do not
            # wait on a model or a prior mutation's I/O.
            if exclusive:
                if task_id.strip() in self._pending_control:
                    raise ActionRefused("a task command is already pending")
                self._pending_control.add(task_id.strip())
                acquired = True
            result = await self._execute_control(op, request, request_id)
            phase = result["phase"]
            outcome = "applied"
            if op == "update":
                state = self.controller.states[result["task_id"]]
                if phase == UPDATING:
                    outcome = "applying"
                elif phase in TERMINAL:
                    outcome = "superseded"
                elif phase not in ("running", PAUSED) or not getattr(state, "plan_confirmed", False):
                    outcome = "rejected"
            elif op == "pause" and phase == PAUSING:
                outcome = "applying"
            elif op in ("pause", "resume") and phase in TERMINAL:
                outcome = "superseded"
            elif op == "resume" and phase != "running":
                outcome = "rejected"
            if outcome == "rejected":
                result["error"] = "resume failed" if op == "resume" else "revision was not applied"
            if cid is not None:
                result.update(self.receipts.set(cid, outcome, **result))
            return result
        except (ActionRefused, NoActiveTask, PermissionDenied, StaleRevision):
            if cid is not None:
                self.receipts.set(cid, "rejected", error="command refused")
            raise
        except (Exception, asyncio.CancelledError):
            if cid is not None:
                self.receipts.set(cid, "unknown", error="verify command status")
            raise
        finally:
            if acquired:
                self._pending_control.discard(task_id.strip())

    async def _execute_control(self, op: str, request: dict, request_id: str | None) -> dict:
        """Run one real TaskController intent. Nothing here is inferred from
        the request except the task id (and, for update, the revision the
        caller was shown)."""
        controller = self.controller
        if controller is None:
            raise ActionRefused("no task controller is attached to this entry")
        task_id = request.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise PermissionDenied(f"{op} needs the task_id it controls")
        task_id = task_id.strip()
        state = controller.states.get(task_id)
        if state is None:
            raise NoActiveTask(f"unknown task {task_id}")
        # Every state-changing op revalidates the current revision on this
        # side too (the Rust bridge always sends task_id + revision). A stale
        # client cannot pause, resume, revise or cancel a newer task version.
        revision = self._check_revision(op, task_id, state, request)
        if state.status in TERMINAL and op != "stop_speaking":
            # The controller answers a finished task with a silent snapshot;
            # the entry says so instead of reporting an accepted no-op.
            raise ActionRefused(f"task {task_id} is {state.status}, not running")
        if op == "update" and state.status == UPDATING:
            raise ActionRefused("the current revision has not been confirmed")
        if op in ("update", "resume") and "voice" in getattr(state, "pause_reasons", ()):
            raise ActionRefused("a voice turn is pending")
        if op == "resume" and getattr(state, "pause_reasons", set()) - {"manual"} and not request.get("command_id"):
            raise ActionRefused("use the explicit resume control after takeover")
        if op == "cancel" and self.hold_queue:
            self.hold_queue()
        previous = state.status
        if self.computer_use is not None and op in ("pause", "update", "cancel"):
            try:
                self.computer_use.cancel_task_confirmations(task_id)
            except Exception:  # noqa: BLE001 - best effort; the write gate still fences
                pass
        if op == "pause":
            if task_id not in self._held_targets:
                self._remember_window(task_id)
                self._held_targets[task_id] = self.capture_target()
            await controller.pause(task_id)
        elif op == "resume":
            await self._resume(task_id, controller)
        elif op == "update":
            if self.voice_turns and task_id not in self._held_targets and self.capture_target() is not None:
                self._remember_window(task_id)
                self._held_targets[task_id] = self.capture_target()
            if self.writer_in_flight(task_id) and hasattr(controller, "hold"):
                self.freeze_input(task_id, "unverified_write")
            await self._update(task_id, revision, request, state, controller)
            if state.status == "running":
                self._held_targets.pop(task_id, None)
        elif op == "cancel":
            await controller.cancel(task_id)
        else:  # stop_speaking
            await controller.stop_speaking(task_id)
        self._record(op, task_id, state, previous)
        try:
            self.events.publish(
                "task.updated", task_id=task_id, revision=int(state.revision),
                payload={"phase": state.status, "op": op},
            )
            if op in ("pause", "update", "cancel"):
                self.events.publish(
                    "control.revoked", task_id=task_id, revision=int(state.revision),
                    payload={"op": op, "phase": state.status, "reason": op},
                )
        except Exception:  # noqa: BLE001 - event observability must not break control
            pass
        return {
            "request_id": request_id or secrets.token_hex(6),
            "task_id": task_id,
            "revision": int(state.revision),
            "accepted": True,
            "phase": state.status,
        }

    def _check_revision(self, op: str, task_id: str, state, request: dict) -> int | None:
        """Validate the caller's revision against the live controller task and
        the runtime task. Required for every state-changing control op;
        ``stop_speaking`` is task-scoped and may omit it."""
        present = request.get("revision") is not None
        if not present:
            if op in REVISION_OPS:
                raise PermissionDenied(f"{op} needs the task revision the caller was shown")
            return None
        revision = request.get("revision")
        if not isinstance(revision, int) or isinstance(revision, bool):
            raise PermissionDenied(f"{op} revision must be an integer")
        if revision != int(state.revision):
            raise StaleRevision(f"task {task_id} is at revision {state.revision}, not {revision}")
        try:
            task = self.runtime.get(task_id)
        except KeyError:
            task = None
        if task is not None and int(task.revision) != revision:
            raise StaleRevision(f"task {task_id} is at revision {task.revision}, not {revision}")
        return revision

    async def _update(self, task_id: str, revision: int | None, request: dict, state, controller) -> None:
        if not isinstance(revision, int) or isinstance(revision, bool):
            raise PermissionDenied("update needs the task revision the caller was shown")
        constraints = request.get("constraints")
        if constraints is None:
            constraints = {}
        if not isinstance(constraints, dict):
            raise PermissionDenied("constraints must be an object")
        reason = request.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            instruction = request.get("instruction")
            reason = instruction if isinstance(instruction, str) else ""
        expected = int(state.revision) + 1
        result = await controller.update(task_id, dict(constraints), reason)
        # Trusted plan check: only the controller state (new revision and
        # phase) and the backend's structured steer result decide. Model
        # prose, model reports of success, or the caller's instruction are
        # never proof. Nothing resumes on a queued/unapplied steer.
        if not isinstance(result, dict):
            return
        if state.status != UPDATING or int(state.revision) != expected or result.get("revision") != expected:
            return
        steer = result.get("steer")
        if not isinstance(steer, dict):
            steer = state.steer if isinstance(state.steer, dict) else {}
        if steer.get("applied") is True:
            if task_id in self._held_targets and not await self.refresh_held_target(task_id):
                if state.status == UPDATING and hasattr(state, "pause_reasons"):
                    state.pause_reasons.add("target_changed")
            # The server took the instruction as a delivery steer into the
            # same session; the new revision is bound and running can resume.
            await controller.confirm_plan(task_id, True, note="steer admitted")
        elif steer.get("status") == "failed":
            note = steer.get("error")
            if not isinstance(note, str) or not note.strip():
                note = state.errors[-1] if state.errors else "steer failed"
            await controller.confirm_plan(task_id, False, note=str(note)[:200])
        # Queued / not applied: stay updating; the old plan never resumes on
        # an unconfirmed steer.

    async def _resume(self, task_id: str, controller) -> None:
        """Section 11.2: the client cannot assert target_ok/last_action_ok.
        They are computed here, and anything unverified is a refusal."""
        state = controller.states[task_id]
        epoch = getattr(state, "execution_epoch", None)
        if state.status not in (PAUSED, PAUSING):
            raise ActionRefused(f"task {task_id} is {state.status}, not paused")
        try:
            self.runtime.get(task_id)
        except KeyError:
            raise ActionRefused("target or last action not verified") from None
        desktop = self.desktop_state
        gateway = self.computer_use
        target_ok = False
        if desktop is not None and desktop.authorized and desktop.scope is not None:
            # The window the pause was taken on must still be the bound one.
            target_ok = self._pause_window.get(task_id) == desktop.scope.window.key()
        if gateway is not None:
            # V2 verify-then-resume: read the actual desktop again instead of
            # replaying the old plan. The previous target window must still be
            # observable and fresh; a changed state revision is reported but
            # does not by itself block resume (the model re-plans from it).
            from freefall.computer_use.gateway import TaskContext

            anchor = self._held_targets.get(task_id)
            remembered = anchor[0] if anchor else self._pause_window_model.get(task_id)
            binding = self.bindings.binding_for_task(task_id) if self.bindings is not None else None
            ctx = TaskContext(
                task_id=task_id,
                task_revision=int(state.revision),
                origin=binding.origin if binding is not None else self.origin,
                attempt_id=binding.attempt_id if binding is not None else None,
                scope_generation=binding.scope_generation if binding is not None else None,
            )
            structured_ok = False
            try:
                if remembered and remembered in gateway.env.windows:
                    view = await gateway.observe(ctx, window_id=remembered, limit=5)
                    tv = view.get("task_view") if isinstance(view, dict) else None
                    structured_ok = isinstance(tv, dict) and tv.get("window_status") == "fresh"
                elif not remembered and "user_takeover" not in getattr(state, "pause_reasons", ()):
                    listed = await gateway.list_windows(ctx)
                    rows = listed.get("windows", []) if isinstance(listed, dict) else []
                    structured_ok = any(r.get("status") in ("fresh", "unknown") for r in rows)
            except Exception:  # noqa: BLE001 - an unreadable desktop verifies nothing
                structured_ok = False
            if desktop is None or not desktop.authorized or desktop.scope is None:
                target_ok = structured_ok
            else:
                target_ok = target_ok and structured_ok
        last_action_ok = self._last_action_ok(task_id)
        if not (target_ok and last_action_ok and self.target_revalidated(task_id)
                and epoch == getattr(state, "execution_epoch", None)):
            raise ActionRefused("target or last action not verified")
        await controller.resume(task_id, target_ok=True, last_action_ok=True)
        if state.status == "running":
            self._held_targets.pop(task_id, None)
            self._remember_window(task_id)

    def _last_action_ok(self, task_id: str) -> bool:
        recovery = self.recovery
        controller = self.controller
        if recovery is None and controller is not None and controller.journal is not None:
            # The bootstrap normally attaches one; this keeps a bare entry honest.
            try:
                recovery = Recovery(controller.journal, controller.backend)
            except Exception:  # noqa: BLE001 - no journal means no verification
                recovery = None
            self.recovery = recovery
        if recovery is None:
            return False
        try:
            decision = recovery.verify_last(task_id)
        except Exception:  # noqa: BLE001 - an unreadable journal verifies nothing
            return False
        return getattr(decision, "action", None) in (SKIP, EXECUTE)

    def _remember_window(self, task_id: str) -> None:
        """Record (or clear) the window a pause belongs to. It is only ever
        compared with what DesktopState reports; the caller never names it."""
        desktop = self.desktop_state
        if desktop is not None and desktop.authorized and desktop.scope is not None:
            self._pause_window[task_id] = desktop.scope.window.key()
        else:
            self._pause_window.pop(task_id, None)
        gateway = self.computer_use
        if gateway is not None:
            try:
                active = gateway.env.active_window or next(iter(gateway.env.windows), None)
                if active:
                    self._pause_window_model[task_id] = active
                else:
                    self._pause_window_model.pop(task_id, None)
            except Exception:  # noqa: BLE001
                self._pause_window_model.pop(task_id, None)
        else:
            self._pause_window_model.pop(task_id, None)

    def _record(self, kind: str, task_id: str, state, previous: str) -> None:
        """One counter step per control op; a watch event only when the phase
        actually changed. The list is bounded, oldest first."""
        self._seq += 1
        if state.status == previous:
            return
        if self.computer_use is not None:
            try:
                self.computer_use.presentation.task_phase(
                    task_id=task_id,
                    task_revision=int(state.revision),
                    phase=state.status,
                    label=None,
                )
            except Exception:  # noqa: BLE001
                pass
        view = self._task_view(task_id, state) if self.controller is not None else None
        self._watch.append(
            {
                "seq": self._seq,
                "kind": kind,
                "task_id": task_id,
                "phase": state.status,
                "revision": int(state.revision),
                "verified_count": view["verified_count"] if view else None,
                "total": view["total"] if view else None,
            }
        )

    def _append_watch(self, event: dict) -> None:
        """One new incremental event with the next sequence number."""
        self._seq += 1
        item = {"seq": self._seq}
        item.update(event)
        self._watch.append(item)

    def _emit_follow(self, entry: dict) -> None:
        if not isinstance(entry, dict):
            return
        payload = {key: entry.get(key) for key in FOLLOW_WATCH_FIELDS}
        self._append_watch({"kind": "follow", **payload})

    def _desktop_fingerprint(self):
        desktop = self.desktop_state
        if desktop is None:
            return None
        authorized = bool(getattr(desktop, "authorized", False)) and getattr(desktop, "scope", None) is not None
        if not authorized:
            return (False, 0, 0, None, None, None)
        scope = desktop.scope
        window = scope.window.key() if scope is not None else None
        return (
            True,
            int(getattr(desktop, "desktop_revision", 0) or 0),
            int(getattr(desktop, "frame_seq", 0) or 0),
            window,
            getattr(desktop, "table_id", None),
            getattr(scope, "task_id", None),
        )

    def _sync_desktop_watch(self) -> None:
        """Append a bounded desktop event when authorization, window,
        desktop_revision or frame_seq changed since the last watch."""
        current = self._desktop_fingerprint()
        previous = self._desktop_last
        if current == previous:
            return
        self._desktop_last = current
        if current is None:
            if previous is not None:
                self._append_watch(
                    {
                        "kind": "desktop",
                        "authorized": False,
                        "revision": 0,
                        "desktop_revision": 0,
                        "frame_seq": 0,
                        "window": None,
                        "table_id": None,
                        "task_id": None,
                        "reason": "target detached",
                    }
                )
            return
        authorized, revision, frame_seq, window, table_id, task_id = current
        if not authorized:
            reason = "no target authorized"
        elif previous is None or not previous[0]:
            reason = "target authorized"
        elif previous[3] != window:
            reason = "target_changed"
        else:
            reason = "changed"
        self._append_watch(
            {
                "kind": "desktop",
                "authorized": authorized,
                "revision": revision,
                "desktop_revision": revision,
                "frame_seq": frame_seq,
                "window": window,
                "table_id": table_id,
                "task_id": task_id,
                "reason": reason,
            }
        )

    def _sync_follow_watch(self) -> None:
        """Resolve every subscription against the current state and append a
        follow event whenever its resolution (upsert/remove/rect/window/...)
        changed. Old annotations are removed instead of keeping stale rects."""
        follow = self.follow
        if follow is None:
            return
        try:
            entries = follow.resolve_all(force=True)
        except Exception:  # noqa: BLE001 - a bad state must not break watch
            return
        current: dict[str, dict] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            annotation_id = entry.get("annotation_id")
            if not isinstance(annotation_id, str) or not annotation_id:
                continue
            current[annotation_id] = entry
            if self._follow_state.get(annotation_id) == entry:
                continue
            self._follow_state[annotation_id] = dict(entry)
            self._emit_follow(entry)
        for annotation_id in list(self._follow_state):
            if annotation_id in current:
                continue
            last = self._follow_state.pop(annotation_id)
            removal = follow.removal_entry(
                annotation_id,
                sub={"task_id": last.get("task_id"), "label": last.get("label")},
                reason="not subscribed",
            )
            self._emit_follow(removal)

    def _sync_computer_use_watch(self) -> None:
        """Bounded watch events from the structured gateway: trusted
        presentation events (action feedback, annotations, phases) and a
        compact window index whenever the structured desktop state changed."""
        gateway = self.computer_use
        if gateway is None:
            return
        try:
            hub = gateway.presentation
            for event in hub.events_since(self._cu_presentation_seq):
                seq = int(event.get("seq", 0) or 0)
                if seq > self._cu_presentation_seq:
                    self._cu_presentation_seq = seq
                self._append_watch({"kind": str(event.get("kind") or "presentation"), "presentation": event})
                self._mirror_presentation_event(event)
            for event in hub.expire():
                seq = int(event.get("seq", 0) or 0)
                if seq > self._cu_presentation_seq:
                    self._cu_presentation_seq = seq
                self._append_watch({"kind": str(event.get("kind") or "presentation"), "presentation": event})
                self._mirror_presentation_event(event)
            rev = int(getattr(gateway.env, "desktop_revision", 0) or 0)
            scope_gen = int(getattr(gateway.env, "scope_generation", 0) or 0)
            if rev != self._cu_desktop_rev or scope_gen != self._cu_scope_gen:
                self._cu_desktop_rev = rev
                self._cu_scope_gen = scope_gen
                self._append_watch(
                    {
                        "kind": "computer_use",
                        "desktop_revision": rev,
                        "scope_generation": scope_gen,
                        "windows": gateway.env.window_index(),
                    }
                )
        except Exception:  # noqa: BLE001 - a bad gateway must not break watch
            return

    def _mirror_presentation_event(self, event: dict) -> None:
        """Publish sanitized presentation events into the unified EventStream."""
        try:
            kind = str(event.get("kind") or "")
            if kind not in ("action.started", "action.result", "annotation.upsert", "annotation.remove",
                            "annotation.clear", "needs_confirmation", "task.phase", "scope.reset"):
                return
            task_id = event.get("task_id")
            revision = event.get("task_revision")
            if kind in ("action.started", "action.result"):
                attempt_id = event.get("attempt_id")
                if not isinstance(attempt_id, str) or not attempt_id:
                    return  # execution event without an attempt identity is not published
                payload = {
                    "action_id": event.get("action_id"), "action": event.get("action"),
                    "outcome": event.get("outcome"),
                    "label": (event.get("presentation") or {}).get("label"),
                }
                self.events.publish(kind, task_id=task_id, revision=revision if isinstance(revision, int) else None,
                                    attempt_id=attempt_id, payload=payload)
                return
            if kind == "needs_confirmation":
                payload = {"action_id": event.get("action_id"), "label": (event.get("presentation") or {}).get("label")}
            elif kind == "annotation.upsert":
                ann = event.get("annotation") or {}
                payload = {"annotation_id": ann.get("annotation_id"), "entity_id": ann.get("entity_id"),
                           "kind": ann.get("kind"), "label": ann.get("label")}
            elif kind == "annotation.remove":
                payload = {"annotation_id": event.get("annotation_id")}
            elif kind == "task.phase":
                payload = {"phase": event.get("phase")}
            else:
                payload = {"reason": event.get("reason")}
            self.events.publish(kind, task_id=task_id, revision=revision if isinstance(revision, int) else None,
                                payload=payload)
        except Exception:  # noqa: BLE001 - event mirroring must not break watch
            pass

    def _sync_watch(self) -> None:
        self._sync_desktop_watch()
        self._sync_follow_watch()
        self._sync_computer_use_watch()

    def _watch_since(self, request: dict) -> dict:
        since = request.get("since", 0)
        if not isinstance(since, int) or isinstance(since, bool) or since < 0:
            raise ValueError("since must be a non-negative integer")
        self._sync_watch()
        return {"seq": self._seq, "events": [dict(event) for event in self._watch if event["seq"] > since]}

    # ------------------------------------------------------ UI v1.2 (section 12)
    def _follow_op(self, op: str, request: dict) -> Any:
        follow = self.follow
        if follow is None:
            raise ActionRefused("desktop follow is not attached to this entry")
        if op == "subscribe":
            entity = request.get("entity")
            if not isinstance(entity, dict):
                raise PermissionDenied("subscribe needs an entity object")
            entity_id = entity.get("entity_id")
            task_id = entity.get("task_id")
            if not isinstance(entity_id, str) or not entity_id.strip():
                raise PermissionDenied("subscribe needs entity.entity_id")
            if not isinstance(task_id, str) or not task_id.strip():
                raise PermissionDenied("subscribe needs entity.task_id")
            entity_id = entity_id.strip()
            task_id = task_id.strip()
            if self.controller is not None and task_id not in self.controller.states:
                raise NoActiveTask(f"unknown task {task_id}")
            label = entity.get("label") if isinstance(entity.get("label"), str) else None
            annotation_id = follow.subscribe(entity_id, task_id, label=label)
            # Answer with the state as it is now, not a throttled earlier one;
            # the same entry is announced through watch.
            entry = follow.resolve_one(annotation_id, force=True)
            self._follow_state[annotation_id] = dict(entry)
            self._emit_follow(entry)
            return entry
        if op == "unsubscribe":
            annotation_id = request.get("annotation_id")
            if not isinstance(annotation_id, str) or not annotation_id.strip():
                raise PermissionDenied("unsubscribe needs an annotation_id")
            annotation_id = annotation_id.strip()
            sub = follow.subscriptions.get(annotation_id)
            removed = bool(follow.unsubscribe(annotation_id))
            if removed:
                entry = follow.removal_entry(annotation_id, sub=sub, reason="unsubscribed")
                self._follow_state.pop(annotation_id, None)
                self._emit_follow(entry)
            else:
                entry = follow.removal_entry(
                    annotation_id,
                    sub=sub or {"task_id": (self._follow_state.get(annotation_id) or {}).get("task_id")},
                    reason="not subscribed",
                )
            # The answer is the removal itself, so the caller can clear it even
            # without watching.
            return {**entry, "removed": removed}
        task_id = request.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise PermissionDenied("resolve needs a task_id")
        return {"task_id": task_id.strip(), "entities": follow.resolve_task(task_id.strip(), force=True)}



    # ------------------------------------------- V2 structured computer use
    async def _desktop_op(self, origin: str, op: str, request: dict) -> Any:
        """Forward one structured tool call to the trusted gateway.

        The task binding (task id + revision) comes from the authenticated
        origin's active write binding; nothing the model sent can name a task,
        revision, scope or owner."""
        gateway = self.computer_use
        if gateway is None:
            raise ActionRefused("computer use is not enabled in this runtime")
        binding = self.bindings.binding(origin) if self.bindings is not None else None
        if binding is None:
            raise NoActiveTask("no active task is bound to this session")
        if op in ("desktop_act", "desktop_batch", "desktop_browser_open", "desktop_office_act", "desktop_visual_act", "desktop_visual_type") and binding.frozen:
            raise ActionRefused("this task attempt is frozen; writes are not permitted")
        from freefall.computer_use.contracts import ComputerUseError, sensitive_target
        from freefall.computer_use.gateway import TaskContext

        task_id, revision = binding.task_id, binding.task_revision
        state = getattr(self.controller, "states", {}).get(task_id)
        committing = bool(getattr(state, "commit_intent", False)) or any(
            sensitive_target(getattr(state, k, "")) for k in ("title", "reason")
        )
        ctx = TaskContext(
            task_id=task_id,
            task_revision=int(revision),
            origin=origin,
            attempt_id=binding.attempt_id,
            scope_generation=binding.scope_generation,
            commit_intent=committing,
        )
        try:
            if op == "desktop_list":
                value = await gateway.list_windows(ctx)
                self._publish_entity_event(ctx, "desktop_list", None)
                return value
            if op == "desktop_observe":
                value = await gateway.observe(
                    ctx,
                    window_id=request.get("window_id"),
                    query=request.get("query"),
                    since_revision=request.get("since_revision"),
                    cursor=request.get("cursor"),
                    limit=request.get("limit"),
                )
                self._publish_entity_event(ctx, "desktop_observe", request.get("window_id"))
                return value
            if op == "desktop_read":
                value = await gateway.read(ctx, entity_id=request.get("entity_id") or "", fields=request.get("fields"))
                self._publish_entity_event(ctx, "desktop_read", request.get("entity_id"))
                return value
            if op == "desktop_find":
                return await gateway.find(
                    ctx,
                    window_id=request.get("window_id"),
                    role=request.get("role"),
                    name=request.get("name"),
                    parent=request.get("parent"),
                    limit=request.get("limit") or 20,
                )
            if op == "desktop_act":
                return await gateway.act(
                    ctx,
                    action=request.get("action") or "",
                    entity_id=request.get("entity_id"),
                    window_id=request.get("window_id"),
                    args=request.get("args") if isinstance(request.get("args"), dict) else {},
                    expected_state_revision=request.get("expected_state_revision"),
                    verify=request.get("verify"),
                )
            if op == "desktop_verify":
                return await gateway.verify(ctx, window_id=request.get("window_id"), expect=request.get("expect"))
            if op == "desktop_wait":
                return await gateway.wait(
                    ctx,
                    window_id=request.get("window_id"),
                    expect=request.get("expect"),
                    timeout_ms=request.get("timeout_ms"),
                )
            if op == "desktop_subscribe":
                return await gateway.subscribe(
                    ctx,
                    entity_id=request.get("entity_id") or "",
                    fields=request.get("fields"),
                    ttl_ms=request.get("ttl_ms"),
                )
            if op == "desktop_batch":
                return await gateway.batch(
                    ctx,
                    actions=request.get("actions") if isinstance(request.get("actions"), list) else [],
                    stop_on_failure=bool(request.get("stop_on_failure", True)),
                )
            if op == "desktop_annotate":
                return await gateway.annotate(
                    ctx,
                    op=request.get("desktop_op") or "upsert",
                    annotation_id=request.get("annotation_id"),
                    entity_id=request.get("entity_id"),
                    kind=request.get("kind") or "outline",
                    style=request.get("style") or "accent",
                    label=request.get("label"),
                    follow=bool(request.get("follow", False)),
                    ttl_ms=request.get("ttl_ms"),
                    response_id=request.get("response_id"),
                )
            if op == "desktop_browser_open":
                return await gateway.browser_open(ctx, url=request.get("url") or "")
            if op == "desktop_office_read":
                value = await gateway.office_read(
                    ctx,
                    app=request.get("app") if isinstance(request.get("app"), str) else "",
                    op=request.get("desktop_op") if isinstance(request.get("desktop_op"), str) else "",
                    args=request.get("args") if isinstance(request.get("args"), dict) else {},
                )
                self._publish_entity_event(ctx, "desktop_office_read", request.get("app"))
                return value
            if op == "desktop_office_act":
                return await gateway.office_act(
                    ctx,
                    app=request.get("app") if isinstance(request.get("app"), str) else "",
                    op=request.get("desktop_op") if isinstance(request.get("desktop_op"), str) else "",
                    args=request.get("args") if isinstance(request.get("args"), dict) else {},
                    expected_revision=request.get("expected_revision"),
                )
            if op == "desktop_visual_locate":
                value = await gateway.visual_locate(
                    ctx,
                    window_id=request.get("window_id") if isinstance(request.get("window_id"), str) else None,
                    query=request.get("query") if isinstance(request.get("query"), str) else None,
                )
                self._publish_entity_event(ctx, "desktop_visual_locate", request.get("window_id"))
                return value
            if op == "desktop_visual_act":
                return await gateway.visual_act(
                    ctx,
                    window_id=request.get("window_id") if isinstance(request.get("window_id"), str) else "",
                    mark_id=request.get("mark_id") if isinstance(request.get("mark_id"), str) else "",
                    expected_capture_revision=request.get("expected_capture_revision"),
                    verify=request.get("verify"),
                )
            if op == "desktop_visual_type":
                return await gateway.visual_type(
                    ctx,
                    window_id=request.get("window_id") if isinstance(request.get("window_id"), str) else "",
                    mark_id=request.get("mark_id") if isinstance(request.get("mark_id"), str) else "",
                    expected_capture_revision=request.get("expected_capture_revision"),
                    text=request.get("text") if isinstance(request.get("text"), str) else "",
                    verify=request.get("verify"),
                )
            raise PermissionDenied(f"unknown desktop op {op!r}")
        except ComputerUseError as exc:
            raise ActionRefused(str(exc)[:200]) from exc


    def _publish_entity_event(self, ctx, op: str, target: str | None) -> None:
        try:
            self.events.publish(
                "entity.updated", task_id=ctx.task_id, revision=int(ctx.task_revision),
                payload={"op": op, "target": target},
            )
        except Exception:  # noqa: BLE001 - observability must not break reads
            pass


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

    # -------------------------------------------------- V2 structured desktop
    async def desktop_call(self, op: str, payload: dict | None = None) -> Any:
        """One structured desktop tool call (desktop_*), same authenticated
        connection as every other op."""
        if not isinstance(op, str) or not op.startswith("desktop_"):
            raise TaskControlError(f"not a structured desktop op: {op!r}")
        body = dict(payload) if isinstance(payload, dict) else {}
        # ``op`` on the wire names the desktop tool; a tool argument also
        # called ``op`` (annotate/office action verb) travels as ``desktop_op``.
        if "op" in body:
            body["desktop_op"] = body.pop("op")
        return await self._call(op, **body)

    # -------------------------------------------------- UI v1.2 (section 11-12)
    async def capabilities(self) -> Any:
        return await self._call("capabilities")

    async def status(self, task_id: str | None = None) -> Any:
        return await self._call("status", **({"task_id": task_id} if task_id else {}))

    async def pause(self, task_id: str, revision: int | None = None) -> Any:
        payload: dict[str, Any] = {"task_id": task_id}
        if revision is not None:
            payload["revision"] = revision
        return await self._call("pause", **payload)

    async def resume(self, task_id: str, revision: int | None = None) -> Any:
        payload: dict[str, Any] = {"task_id": task_id}
        if revision is not None:
            payload["revision"] = revision
        return await self._call("resume", **payload)

    async def update(self, task_id: str, *, revision: int, instruction: str = "", constraints: dict | None = None) -> Any:
        # The revision is what the caller was shown; the entry refuses a stale one.
        return await self._call(
            "update",
            task_id=task_id,
            revision=revision,
            instruction=instruction,
            constraints=dict(constraints or {}),
        )

    async def cancel(self, task_id: str, revision: int | None = None) -> Any:
        payload: dict[str, Any] = {"task_id": task_id}
        if revision is not None:
            payload["revision"] = revision
        return await self._call("cancel", **payload)

    async def stop_speaking(self, task_id: str) -> Any:
        return await self._call("stop_speaking", task_id=task_id)

    async def watch(self, *, since: int = 0) -> Any:
        return await self._call("watch", since=int(since))

    async def subscribe(self, *, entity_id: str, task_id: str, label: str | None = None) -> Any:
        return await self._call("subscribe", entity={"entity_id": entity_id, "task_id": task_id, "label": label})

    async def unsubscribe(self, annotation_id: str) -> Any:
        return await self._call("unsubscribe", annotation_id=annotation_id)

    async def resolve(self, task_id: str) -> Any:
        return await self._call("resolve", task_id=task_id)

    async def events_snapshot(self) -> Any:
        return await self._call("events_snapshot")

    async def events_since(self, since: int = 0) -> Any:
        return await self._call("events_since", since=int(since))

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
