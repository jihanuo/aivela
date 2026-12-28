"""The task interface Aivela's controller talks to.

Exactly six operations: ``submit``, ``status``, ``steer``, ``interrupt``,
``resume`` and ``events``. One task maps to one OpenCode session. ``submit``
prompts first with ``resume=true`` (OpenCode 1.19.6 only runs the agent loop
when resume is true) and then opens the event stream with ``after=0``: the
durable events are replayed, so nothing is lost while the response headers
waited for the first event. The listener runs on its own task, so no network
wait, model run or listener lifetime is ever parked in a caller's job.

Turn completion follows the real 1.19.6 durable events: a
``session.next.step.ended`` with a finish other than ``tool-calls``, once
``GET /session/status`` no longer lists the session as busy, completes the
task; ``session.next.step.failed`` and ``session.error`` fail it. Legacy
``session.idle``/``session.status`` events are still honoured for older
servers and scripted tests.

``resume`` is a local adapter: it reads the session's history, checks what
was admitted and whether the turn finished (idle, non-tool-call
``step.ended``, or a failure), and only then continues. It does not pretend
the server can restore a running turn.

``steer`` reports what the server did with the instruction: this version
admits a steer only into a running turn and otherwise queues it, and a
queued instruction is reported as queued, never as applied.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from .client import OpenCodeClient, OpenCodeError
from .events import NormalizedEvent, SessionEvents

log = logging.getLogger("aivela.runtime.opencode")

DEFAULT_MAX_EVENTS = 256

# Event types that end a turn or report the session's state.
IDLE = "session.idle"
STATUS = "session.status"
ERROR = "session.error"
ADMITTED = "session.next.prompt.admitted"
PROMPTED = "session.next.prompted"
STEP_STARTED = "session.next.step.started"
STEP_ENDED = "session.next.step.ended"
STEP_FAILED = "session.next.step.failed"
TOOL_CALLED = "session.next.tool.called"
TOOL_SUCCESS = "session.next.tool.success"
TOOL_FAILED = "session.next.tool.failed"
TEXT_STARTED = "session.next.text.started"
TEXT_DELTA = "session.next.text.delta"
TEXT_ENDED = "session.next.text.ended"
REASONING_PREFIX = "session.next.reasoning."

_WORKING_KINDS = frozenset(
    {
        ADMITTED,
        PROMPTED,
        STEP_STARTED,
        STEP_ENDED,
        TOOL_CALLED,
        TOOL_SUCCESS,
        TOOL_FAILED,
        TEXT_STARTED,
        TEXT_DELTA,
        TEXT_ENDED,
    }
)

# A step that ended with a non-tool-call finish normally clears the server's
# busy flag immediately; poll briefly in the listener, then continue in the
# background rather than blocking event delivery.
IDLE_POLL_INTERVAL_S = 0.05
IDLE_POLL_ATTEMPTS = 5
IDLE_BACKGROUND_TIMEOUT_S = 10.0


@dataclass
class TaskState:
    task_id: str
    session_id: str
    revision: int = 0
    status: str = "starting"  # starting | running | idle | done | interrupted | failed | unknown
    admitted: list[dict] = field(default_factory=list)
    events: deque[NormalizedEvent] = field(default_factory=lambda: deque(maxlen=DEFAULT_MAX_EVENTS))
    errors: list[str] = field(default_factory=list)
    completion: asyncio.Event = field(default_factory=asyncio.Event)
    completion_notified: bool = False
    outcome: dict | None = None
    steer: dict | None = None
    listener: asyncio.Task | None = field(default=None, repr=False)
    stream: SessionEvents | None = field(default=None, repr=False)
    # Signalled after every event is appended: `events()` waits on it.
    changed: asyncio.Condition = field(default_factory=asyncio.Condition, repr=False)
    # De-duplication across reconnects/replays: server event ids and durable
    # sequence numbers are unique per session.
    _seen_ids: deque = field(default_factory=lambda: deque(maxlen=2048), repr=False)
    _last_seq: int | None = field(default=None, repr=False)
    # v1 tool-capable route (see OpenCodeClient.prompt_async_v1).
    use_v1: bool = False
    _v1_prompt_text: str = field(default="", repr=False)
    _v1_seen: set = field(default_factory=set, repr=False)
    _v1_turn: int = 0

    def snapshot(self) -> dict:
        last = self.events[-1].summary() if self.events else None
        return {
            "task_id": self.task_id,
            "session_id": self.session_id,
            "revision": self.revision,
            "status": self.status,
            "admitted": len(self.admitted),
            "steer": self.steer,
            "outcome": self.outcome,
            "errors": self.errors[-3:],
            "last_event": last,
        }


def _running(event: NormalizedEvent) -> bool:
    """Does this event show the session working on the task?"""
    if event.kind in _WORKING_KINDS or event.kind.startswith(REASONING_PREFIX):
        return True
    if event.kind == STATUS:
        status = event.data.get("status")
        return isinstance(status, dict) and status.get("type") == "busy"
    return False


def _session_busy(status: dict | None, session_id: str) -> bool:
    if not isinstance(status, dict):
        return False
    entry = status.get(session_id)
    return isinstance(entry, dict) and entry.get("type") == "busy"


def _error_outcome(kind: str) -> dict:
    message = "the session reported an error" if kind == ERROR else "a step failed"
    return {"status": "failed", "error": message, "event": kind}


def _finish_from_events(events: list[NormalizedEvent], session_id: str) -> tuple[str, str | None] | None:
    """The terminal outcome named by events, or None.

    Returns ``(status, detail)``: ``("done", finish-or-"idle")`` or
    ``("failed", kind)``. Order matters: the last terminal event wins.
    """
    terminal: tuple[str, str | None] | None = None
    for event in events:
        if event.kind == IDLE:
            terminal = ("done", "idle")
        elif event.kind in (ERROR, STEP_FAILED):
            terminal = ("failed", event.kind)
        elif event.kind == STEP_ENDED:
            finish = event.data.get("finish")
            if finish != "tool-calls":
                terminal = ("done", str(finish) if finish is not None else None)
    return terminal


class OpenCodeBackend:
    def __init__(
        self,
        client: OpenCodeClient,
        *,
        max_events: int = DEFAULT_MAX_EVENTS,
        provider: str | None = None,
        model: str | None = None,
        use_v1: bool | None = None,
    ):
        self.client = client
        self.max_events = max_events
        self.provider = provider
        self.model = model
        # OpenCode 1.19.6's v2 prompt route does not expose configured MCP
        # tools to the model; production (provider+model configured, real
        # OpenCodeClient) uses the v1 tool-capable route. Scripted test
        # clients without the v1 methods keep the v2 event route unless a
        # test opts in explicitly with use_v1=True.
        if use_v1 is None:
            self.use_v1 = bool(provider and model and hasattr(client, "prompt_async_v1"))
        else:
            self.use_v1 = bool(use_v1)
        self._tasks: dict[str, TaskState] = {}
        self._task_seq = 0
        self._background: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ submit
    async def submit(self, text: str, *, task_id: str | None = None, title: str | None = None) -> dict:
        """Create the task's session, admit the prompt and start following it
        in the background. v1 route: prompt_async + message polling (exposes
        MCP tools); v2 route: durable events (legacy/text-only)."""
        if not text.strip():
            raise ValueError("submit needs text")
        task_id = task_id or self._next_task_id()
        if task_id in self._tasks:
            raise ValueError(f"task {task_id} already has a session")
        if self.use_v1:
            return await self._submit_v1(text, task_id=task_id, title=title)
        session = await self.client.create_session(title=title or f"Aivela task {task_id}")
        session_id = session.get("id")
        if not isinstance(session_id, str) or not session_id.startswith("ses_"):
            raise OpenCodeError(f"create_session: no session id in {str(session)[:200]}")
        state = TaskState(task_id=task_id, session_id=session_id)
        state.events = deque(maxlen=self.max_events)
        state.stream = SessionEvents(self.client, session_id, max_events=self.max_events, after=0)
        self._tasks[task_id] = state
        try:
            # Prompt first: OpenCode only starts the loop when resume=true.
            admitted = await self.client.prompt(session_id, text, delivery="steer", resume=True)
            state.admitted.append(admitted)
            state.status = "running"
            # Then subscribe with after=0: durable events replay, including
            # the admitted prompt, so nothing between prompt and open is lost.
            await state.stream.open()
        except BaseException:
            await state.stream.aclose()
            self._tasks.pop(task_id, None)
            raise
        state.listener = asyncio.create_task(self._listen(state), name=f"aivela-opencode-{task_id}")
        return {
            "task_id": task_id,
            "session_id": session_id,
            "message_id": admitted.get("id"),
            "admitted_seq": admitted.get("admittedSeq"),
            "delivery": admitted.get("delivery"),
            "status": state.status,
        }

    # ------------------------------------------------------------ v1 route
    async def _v1_prompt(self, state: TaskState, text: str) -> None:
        # Reserve before network I/O. A stale poll while prompt_async is
        # pending must never finish the preceding instruction as this turn.
        state._v1_turn += 1
        await self.client.prompt_async_v1(
            state.session_id,
            text,
            provider=self.provider,
            model=self.model,
        )

    async def _v1_append(self, state: TaskState, kind: str, data: dict, *, eid: str) -> None:
        event = NormalizedEvent(
            kind=kind,
            session_id=state.session_id,
            event_id=eid,
            seq=None,
            timestamp=time.time(),
            data={"sessionID": state.session_id, "timestamp": int(time.time() * 1000), **data},
        )
        await self._append(state, event)

    async def _submit_v1(self, text: str, *, task_id: str, title: str | None = None) -> dict:
        session = await self.client.create_session(title=title or f"Aivela task {task_id}")
        session_id = session.get("id")
        if not isinstance(session_id, str) or not session_id.startswith("ses_"):
            raise OpenCodeError(f"create_session: no session id in {str(session)[:200]}")
        state = TaskState(task_id=task_id, session_id=session_id, use_v1=True)
        state.events = deque(maxlen=self.max_events)
        state._v1_prompt_text = text
        self._tasks[task_id] = state
        try:
            await self._v1_prompt(state, text)
        except BaseException:
            self._tasks.pop(task_id, None)
            raise
        message_id = f"msg_v1_{task_id}"
        admitted = {
            "id": message_id,
            "sessionID": session_id,
            "delivery": "steer",
            "admittedSeq": None,
            "timeCreated": int(time.time() * 1000),
        }
        state.admitted.append(admitted)
        state.status = "running"
        await self._v1_append(
            state,
            ADMITTED,
            {"messageID": message_id, "prompt": {"text": text}, "delivery": "steer"},
            eid=f"v1:{session_id}:admitted:{len(state.admitted)}",
        )
        state.listener = asyncio.create_task(self._listen_v1(state), name=f"aivela-opencode-v1-{task_id}")
        return {
            "task_id": task_id,
            "session_id": session_id,
            "message_id": message_id,
            "admitted_seq": None,
            "delivery": "steer",
            "status": state.status,
        }

    async def _listen_v1(self, state: TaskState) -> None:
        """Follow a v1 session by reading its message list and busy status.

        The v1 message route exposes MCP tools to the model; its events are
        recorded in the message list rather than the v2 durable event stream.
        Each new text/tool part becomes one normalized event (deduplicated by
        message/part ids); a non-tool-call assistant finish with the session
        not busy is completion. Poll errors fail closed as unknown."""
        errors = 0
        idle_reads = 0
        try:
            while not state.completion.is_set():
                try:
                    messages = await self.client.messages_v1(state.session_id)
                    server_status = await self.client.status()
                    errors = 0
                except asyncio.CancelledError:
                    raise
                except OpenCodeError as exc:
                    errors += 1
                    state.errors.append(str(exc)[:200])
                    if errors >= 5:
                        await self._v1_append(
                            state,
                            ERROR,
                            {"error": "the OpenCode server is unreachable"},
                            eid=f"v1:{state.session_id}:unreachable",
                        )
                        await self._finish(state, "unknown", {"status": "unknown", "error": "server unreachable"})
                        return
                    await asyncio.sleep(0.25)
                    continue
                assistants = []
                users = 0
                parent = None
                for message in messages:
                    info = message.get("info") if isinstance(message.get("info"), dict) else {}
                    if info.get("role") == "user":
                        users += 1
                        parent = info.get("id")
                        assistants.clear()
                        continue
                    if info.get("role") != "assistant":
                        continue
                    if users < state._v1_turn or (parent and info.get("parentID") not in (None, parent)):
                        continue
                    assistants.append(message)
                    mid = str(info.get("id") or "")
                    for part in message.get("parts") or []:
                        if not isinstance(part, dict):
                            continue
                        ptype = part.get("type")
                        pid = str(part.get("id") or "")
                        if ptype == "text":
                            txt = part.get("text")
                            key = f"{mid}:text:{pid}"
                            if isinstance(txt, str) and txt.strip() and key not in state._v1_seen:
                                state._v1_seen.add(key)
                                await self._v1_append(
                                    state, TEXT_STARTED, {"messageID": mid, "textID": pid}, eid=f"v1:{key}:start"
                                )
                                await self._v1_append(
                                    state,
                                    TEXT_ENDED,
                                    {"messageID": mid, "textID": pid, "text": txt},
                                    eid=f"v1:{key}:end",
                                )
                        elif ptype == "tool":
                            tool = str(part.get("tool") or "")
                            call_id = str(part.get("callID") or pid)
                            tstate = part.get("state") if isinstance(part.get("state"), dict) else {}
                            tstatus = tstate.get("status")
                            ckey = f"{mid}:tool:{call_id}"
                            if ckey not in state._v1_seen:
                                state._v1_seen.add(ckey)
                                await self._v1_append(
                                    state,
                                    TOOL_CALLED,
                                    {"tool": tool, "toolName": tool, "callID": call_id, "messageID": mid},
                                    eid=f"v1:{ckey}:called",
                                )
                            if tstatus in ("completed", "error"):
                                skey = f"{ckey}:{tstatus}"
                                if skey not in state._v1_seen:
                                    state._v1_seen.add(skey)
                                    kind = TOOL_SUCCESS if tstatus == "completed" else TOOL_FAILED
                                    await self._v1_append(
                                        state,
                                        kind,
                                        {
                                            "tool": tool,
                                            "callID": call_id,
                                            "messageID": mid,
                                            "error": tstate.get("error") if tstatus == "error" else None,
                                        },
                                        eid=f"v1:{skey}",
                                    )
                busy = _session_busy(server_status, state.session_id)
                last_info = (assistants[-1].get("info") or {}) if assistants and users >= state._v1_turn else {}
                last_finish = last_info.get("finish")
                last_error = last_info.get("error")
                if last_error and not busy:
                    await self._v1_append(
                        state,
                        ERROR,
                        {"error": str(last_error)[:200], "messageID": last_info.get("id")},
                        eid=f"v1:{state.session_id}:error:{last_info.get('id')}",
                    )
                    await self._finish(state, "failed", _error_outcome(ERROR))
                    return
                if not busy and last_info:
                    if last_finish and last_finish != "tool-calls":
                        mid = str(last_info.get("id") or "")
                        await self._v1_append(
                            state,
                            STEP_ENDED,
                            {"assistantMessageID": mid, "finish": last_finish},
                            eid=f"v1:{state.session_id}:step-ended:{mid}:{last_finish}",
                        )
                        await self._finish(state, "done", {"status": "done", "finish": last_finish})
                        return
                    if last_finish == "tool-calls":
                        idle_reads += 1
                        if idle_reads >= 8:
                            mid = str(last_info.get("id") or "")
                            await self._v1_append(
                                state,
                                STEP_ENDED,
                                {"assistantMessageID": mid, "finish": last_finish},
                                eid=f"v1:{state.session_id}:step-ended:{mid}:{last_finish}",
                            )
                            await self._finish(state, "done", {"status": "done", "finish": last_finish})
                            return
                    else:
                        idle_reads = 0
                else:
                    idle_reads = 0
                await asyncio.sleep(0.15)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the listener must never take the app down
            state.errors.append(f"{type(exc).__name__}: {exc}"[:200])
            await self._finish(state, "unknown", {"status": "unknown"})

    def task_ids(self) -> list[str]:
        """Every task this backend runs, in submission order."""
        return list(self._tasks)

    def _next_task_id(self) -> str:
        self._task_seq += 1
        return f"oc_{self._task_seq}"

    def _state(self, task_id: str) -> TaskState:
        state = self._tasks.get(task_id)
        if state is None:
            raise KeyError(f"unknown task {task_id}")
        return state

    # ---------------------------------------------------------------- listener
    async def _listen(self, state: TaskState) -> None:
        stream = state.stream
        if stream is None:
            return
        try:
            async for event in stream.stream():
                await self._append(state, event)
                if state.completion.is_set():
                    # An event of the turn the user stopped, arriving after
                    # the task ended: kept for the record, changes nothing.
                    continue
                if _running(event):
                    state.status = "running"
                if event.kind == IDLE and state.admitted:
                    await self._finish(state, "done", {"status": "done"})
                elif event.kind in (ERROR, STEP_FAILED):
                    await self._finish(state, "failed", _error_outcome(event.kind))
                elif event.kind == STEP_ENDED:
                    finish = event.data.get("finish")
                    if finish != "tool-calls":
                        await self._complete_after_step(state, finish)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the listener must never take the app down
            state.errors.append(f"{type(exc).__name__}: {exc}"[:200])
            await self._finish(state, "unknown")
            return
        # The stream ended (server restart, network): what came after the
        # last event is in history, and only history can say how it ended.
        if not state.completion.is_set():
            await self._complete_from_history(state, stream)

    async def _complete_after_step(self, state: TaskState, finish: Any) -> None:
        """Complete a turn whose step ended with a non-tool-call finish once
        the server no longer reports the session busy."""
        outcome = {"status": "done", "finish": finish}
        for _ in range(IDLE_POLL_ATTEMPTS):
            if state.completion.is_set():
                return
            try:
                status = await self.client.status()
            except OpenCodeError:
                status = None
            if status is None or not _session_busy(status, state.session_id):
                await self._finish(state, "done", outcome)
                return
            await asyncio.sleep(IDLE_POLL_INTERVAL_S)
        task = asyncio.create_task(
            self._finish_when_idle(state, finish), name=f"aivela-opencode-idle-{state.task_id}"
        )
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _finish_when_idle(self, state: TaskState, finish: Any) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + IDLE_BACKGROUND_TIMEOUT_S
        while not state.completion.is_set() and loop.time() < deadline:
            await asyncio.sleep(IDLE_POLL_INTERVAL_S)
            if state.completion.is_set():
                return
            try:
                status = await self.client.status()
            except OpenCodeError:
                status = None
            if status is None or not _session_busy(status, state.session_id):
                await self._finish(state, "done", {"status": "done", "finish": finish})
                return
        if not state.completion.is_set():
            # The durable finish is authoritative even if status stayed busy.
            await self._finish(state, "done", {"status": "done", "finish": finish})

    async def _complete_from_history(self, state: TaskState, stream: SessionEvents) -> None:
        try:
            missed = await stream.resync()
        except OpenCodeError as exc:
            state.errors.append(str(exc)[:200])
            await self._finish(state, "unknown")
            return
        for event in missed:
            await self._append(state, event)
        if state.completion.is_set():
            return
        try:
            status = await self.client.status()
        except OpenCodeError:
            status = None
        busy = _session_busy(status, state.session_id)
        terminal = _finish_from_events(missed, state.session_id)
        if terminal is not None:
            outcome, detail = terminal
            if outcome == "failed":
                await self._finish(state, "failed", _error_outcome(str(detail)))
                return
            if detail == "idle" or not busy:
                payload: dict = {"status": "done"}
                if detail != "idle":
                    payload["finish"] = detail
                await self._finish(state, "done", payload)
                return
        await self._finish(state, "unknown")

    async def _append(self, state: TaskState, event: NormalizedEvent) -> bool:
        """Append once: replays and reconnect resyncs can repeat events."""
        if event.event_id and event.event_id in state._seen_ids:
            return False
        if event.event_id:
            state._seen_ids.append(event.event_id)
        if event.seq is not None and state._last_seq is not None and event.seq <= state._last_seq:
            return False
        if event.seq is not None:
            state._last_seq = event.seq if state._last_seq is None else max(state._last_seq, event.seq)
        state.events.append(event)
        async with state.changed:
            state.changed.notify_all()
        return True

    async def _finish(self, state: TaskState, status: str, outcome: dict | None = None) -> None:
        """End the task once. A late or repeated completion changes nothing."""
        if state.completion_notified:
            return
        state.status = status
        state.outcome = outcome or {"status": status}
        state.completion_notified = True
        state.completion.set()
        async with state.changed:
            state.changed.notify_all()
        log.info("opencode task %s ended: %s", state.task_id, status)

    async def wait(self, task_id: str, *, timeout: float | None = None) -> dict:
        """Block until the task ends (or `timeout`), then return its state.
        For a caller that follows one task, like the Live delegate's
        completion note; the listener keeps running on its own."""
        state = self._state(task_id)
        if timeout is None:
            await state.completion.wait()
        else:
            await asyncio.wait_for(state.completion.wait(), timeout)
        return state.snapshot()

    async def close(self) -> None:
        """Stop every listener of this backend and close their streams."""
        for state in list(self._tasks.values()):
            if state.listener is not None and not state.listener.done():
                state.listener.cancel()
        background = [t for t in self._background if not t.done()]
        for task in background:
            task.cancel()
        listeners = [s.listener for s in self._tasks.values() if s.listener is not None]
        pending = listeners + background
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._background.clear()
        for state in list(self._tasks.values()):
            if state.stream is not None:
                await state.stream.aclose()

    # ------------------------------------------------------------------ status
    async def status(self, task_id: str) -> dict:
        """The task's state and the server's own view of its session. Reads
        only: it never submits anything and never starts a task."""
        state = self._state(task_id)
        snapshot = state.snapshot()
        try:
            server_status = await self.client.status()
        except OpenCodeError as exc:
            snapshot["server"] = "unreachable"
            snapshot["errors"] = snapshot["errors"] + [str(exc)[:200]]
            return snapshot
        entry = server_status.get(state.session_id)
        if isinstance(entry, dict):
            snapshot["server"] = entry.get("type", "unknown")
        elif server_status:
            snapshot["server"] = "unknown"
        else:
            snapshot["server"] = "idle" if state.admitted else "unknown"
        if state.status == "running" and snapshot["server"] == "idle":
            snapshot["status"] = "idle" if not state.completion.is_set() else state.status
        return snapshot

    # ------------------------------------------------------------------- steer
    async def steer(self, task_id: str, text: str) -> dict:
        """Send a modification into the running session. ``applied`` is true
        only when the server took it as a steer; a queued instruction is
        reported as queued, so the UI can say "pending", not "updated".

        Resume is explicitly true so the server schedules the agent loop if
        the steer is admitted as a fresh prompt."""
        state = self._state(task_id)
        if not text.strip():
            raise ValueError("steer needs text")
        if state.completion.is_set():
            raise OpenCodeError(f"task {task_id} is not running")
        if state.use_v1:
            try:
                await self._v1_prompt(state, text)
            except OpenCodeError:
                state.steer = {"applied": False, "status": "failed"}
                raise
            # The v1 prompt_async route admits a new user message into the
            # running session's agent loop; it has no delivery field, so an
            # accepted request is reported as applied. The controller's
            # trusted plan check still gates the new revision.
            state.steer = {
                "message_id": None,
                "admitted_seq": None,
                "applied": True,
                "status": "applied",
                "delivery": "steer",
            }
            state.revision += 1
            return dict(state.steer, task_id=task_id, revision=state.revision)
        try:
            result = await self.client.prompt(state.session_id, text, delivery="steer", resume=True)
        except OpenCodeError:
            state.steer = {"applied": False, "status": "failed"}
            raise
        delivery = result.get("delivery")
        applied = delivery == "steer"
        state.steer = {
            "message_id": result.get("id"),
            "admitted_seq": result.get("admittedSeq"),
            "applied": applied,
            "status": "applied" if applied else "queued",
        }
        state.revision += 1
        return dict(state.steer, task_id=task_id, revision=state.revision)

    # --------------------------------------------------------------- interrupt
    async def interrupt(self, task_id: str) -> dict:
        """Stop the session's current turn. Completed work is not undone."""
        state = self._state(task_id)
        if state.use_v1:
            try:
                await self.client.abort_v1(state.session_id)
            except OpenCodeError:
                # Fall back to the v2 interrupt endpoint; one of them must
                # reach the running session before we claim it interrupted.
                await self.client.interrupt(state.session_id)
        else:
            await self.client.interrupt(state.session_id)
        if not state.completion.is_set():
            await self._finish(state, "interrupted", {"status": "interrupted"})
        return {"task_id": task_id, "status": state.status}

    # ------------------------------------------------------------------ resume
    @staticmethod
    def _history_terminal(events: list[dict], last_admit_seq: int) -> tuple[str, str | None] | None:
        """Terminal outcome in history after the last admitted prompt."""
        terminal: tuple[str, str | None] | None = None
        for event in events:
            durable = event.get("durable") if isinstance(event.get("durable"), dict) else {}
            seq = durable.get("seq") if isinstance(durable, dict) else None
            if isinstance(seq, int) and not isinstance(seq, bool) and seq <= last_admit_seq:
                continue
            kind = event.get("type")
            if kind == IDLE:
                terminal = ("done", "idle")
            elif kind in (ERROR, STEP_FAILED):
                terminal = ("failed", str(kind))
            elif kind == STEP_ENDED:
                data = event.get("data") if isinstance(event.get("data"), dict) else {}
                finish = data.get("finish")
                if finish != "tool-calls":
                    terminal = ("done", str(finish) if finish is not None else None)
        return terminal

    async def _resume_v1(self, task_id: str, state: TaskState) -> dict:
        """Resume a v1 session from its message list: if the last user prompt
        has no finished assistant answer and the session is idle, send it
        again as a new v1 prompt; if it already finished, settle as done."""
        try:
            server_status = await self.client.status()
        except OpenCodeError as exc:
            raise OpenCodeError(f"cannot resume while the server is unreachable: {exc}") from exc
        if _session_busy(server_status, state.session_id):
            state.status = "running"
            return {"task_id": task_id, "status": "running", "resumed": False}
        messages = await self.client.messages_v1(state.session_id)
        last_user_text = None
        last_assistant = None
        for message in messages:
            info = message.get("info") if isinstance(message.get("info"), dict) else {}
            role = info.get("role")
            if role == "user":
                parts = message.get("parts") or []
                texts = [p.get("text") for p in parts if isinstance(p, dict) and p.get("type") == "text"]
                text = " ".join(t for t in texts if isinstance(t, str)).strip()
                if text:
                    last_user_text = text
                    last_assistant = None
            elif role == "assistant":
                last_assistant = message
        if last_assistant is not None:
            info = last_assistant.get("info") if isinstance(last_assistant.get("info"), dict) else {}
            finish = info.get("finish")
            if info.get("error"):
                await self._finish(state, "failed", _error_outcome(ERROR))
                return {"task_id": task_id, "status": "failed", "resumed": False, "reason": "already failed"}
            if finish and finish != "tool-calls":
                await self._finish(state, "done", {"status": "done", "finish": finish})
                return {"task_id": task_id, "status": "done", "resumed": False, "reason": "already finished"}
        text = last_user_text or state._v1_prompt_text
        if not isinstance(text, str) or not text.strip():
            return {"task_id": task_id, "status": "unknown", "resumed": False, "reason": "no prompt to resume"}
        old_listener = state.listener
        if old_listener is not None and not old_listener.done():
            old_listener.cancel()
            try:
                await old_listener
            except BaseException:
                pass
        try:
            await self._v1_prompt(state, text)
        except BaseException:
            raise
        state.admitted.append(
            {
                "id": f"msg_v1_{task_id}_r{len(state.admitted) + 1}",
                "sessionID": state.session_id,
                "delivery": "steer",
                "admittedSeq": None,
            }
        )
        state.status = "running"
        state.revision += 1
        state.outcome = None
        state.completion_notified = False
        state.completion = asyncio.Event()
        state.listener = asyncio.create_task(self._listen_v1(state), name=f"aivela-opencode-v1-{task_id}")
        return {
            "task_id": task_id,
            "status": "running",
            "resumed": True,
            "message_id": state.admitted[-1]["id"],
            "revision": state.revision,
        }

    async def resume_after_takeover(self, task_id: str) -> dict:
        """Replan in the same tool-enabled session, never replay the last user action."""
        state = self._state(task_id)
        if state.completion.is_set():
            return {"task_id": task_id, "resumed": False, "status": state.status}
        result = await self.steer(task_id, (
            "The user has explicitly returned control after editing the application. "
            "Discard all previous coordinates, pending actions and cached observations. "
            "First observe the original authorized window again with desktop_observe. "
            "Read the current application data before planning the remaining work. "
            "Preserve user edits, skip completed steps and never repeat an uncertain write. "
            "If the target or outcome is ambiguous, stop and ask the user."
        ))
        return {"task_id": task_id, "resumed": result.get("applied") is True
                and not state.completion.is_set(), "status": result["status"]}

    async def resume(self, task_id: str) -> dict:
        """Local resume: read the history, verify the session, and continue
        only when the last admitted prompt never finished. When the session
        is still working, or already finished/failed, nothing is sent."""
        state = self._state(task_id)
        if state.use_v1:
            return await self._resume_v1(task_id, state)
        history = await self.client.history(state.session_id)
        events = [e for e in history if isinstance(e, dict)]
        foreign = [
            e
            for e in events
            if isinstance(e.get("durable"), dict) and e["durable"].get("aggregateID") not in (None, state.session_id)
        ]
        if foreign:
            raise OpenCodeError(f"history of task {task_id} names another session")
        try:
            server_status = await self.client.status()
        except OpenCodeError as exc:
            raise OpenCodeError(f"cannot resume while the server is unreachable: {exc}") from exc
        if _session_busy(server_status, state.session_id):
            state.status = "running"
            return {"task_id": task_id, "status": "running", "resumed": False}
        admitted = [e for e in events if e.get("type") == ADMITTED]
        if not admitted:
            return {"task_id": task_id, "status": state.status, "resumed": False, "reason": "nothing was admitted"}
        last_admit = admitted[-1]
        durable = last_admit.get("durable") if isinstance(last_admit.get("durable"), dict) else {}
        last_admit_seq = durable.get("seq") or 0
        if not isinstance(last_admit_seq, int) or isinstance(last_admit_seq, bool):
            last_admit_seq = 0
        terminal = self._history_terminal(events, last_admit_seq)
        if terminal is not None:
            outcome, detail = terminal
            if outcome == "failed":
                await self._finish(state, "failed", _error_outcome(str(detail)))
                return {
                    "task_id": task_id,
                    "status": "failed",
                    "resumed": False,
                    "reason": "already failed",
                }
            payload: dict = {"status": "done"}
            if detail != "idle":
                payload["finish"] = detail
            await self._finish(state, "done", payload)
            return {"task_id": task_id, "status": "done", "resumed": False, "reason": "already finished"}
        data = last_admit.get("data") if isinstance(last_admit.get("data"), dict) else {}
        if data.get("delivery") == "queue":
            return {"task_id": task_id, "status": "queued", "resumed": False, "reason": "still queued"}
        prompt = data.get("prompt") or {}
        text = prompt.get("text") if isinstance(prompt, dict) else None
        if not isinstance(text, str) or not text.strip():
            return {"task_id": task_id, "status": "unknown", "resumed": False, "reason": "no prompt to resume"}
        # The admitted prompt never finished: send it again as a new prompt
        # (resume=true) in the same session. Open the stream with after=0
        # first: history already holds durable events, so the replay returns
        # headers immediately and the prompt cannot deadlock on the stream.
        old_listener = state.listener
        if old_listener is not None and not old_listener.done():
            old_listener.cancel()
            try:
                await old_listener
            except BaseException:
                pass
        stream = SessionEvents(self.client, state.session_id, max_events=self.max_events, after=0)
        try:
            await stream.open()
            result = await self.client.prompt(state.session_id, text, delivery="steer", resume=True)
        except BaseException:
            await stream.aclose()
            raise
        old_stream = state.stream
        state.stream = stream
        if old_stream is not None and old_stream is not stream:
            await old_stream.aclose()
        state.admitted.append(result)
        state.status = "running"
        state.revision += 1
        state.outcome = None
        state.completion_notified = False
        state.completion = asyncio.Event()
        state.listener = asyncio.create_task(self._listen(state), name=f"aivela-opencode-{task_id}")
        return {
            "task_id": task_id,
            "status": "running",
            "resumed": True,
            "resumed_from": data.get("messageID"),
            "message_id": result.get("id"),
            "revision": state.revision,
        }

    # ------------------------------------------------------------------ events
    async def events(self, task_id: str, *, after: int = 0) -> AsyncIterator[NormalizedEvent]:
        """The task's events from index ``after``, then the ones that come.
        Ends when the task is finished and its events were all delivered."""
        state = self._state(task_id)
        cursor = after
        while True:
            while cursor < len(state.events):
                event = state.events[cursor]
                cursor += 1
                yield event
            if state.completion.is_set():
                return
            async with state.changed:
                if cursor >= len(state.events) and not state.completion.is_set():
                    await state.changed.wait()
