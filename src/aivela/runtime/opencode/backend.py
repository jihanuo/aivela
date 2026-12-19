"""The task interface Aivela's controller talks to.

Exactly six operations: ``submit``, ``status``, ``steer``, ``interrupt``,
``resume`` and ``events``. One task maps to one OpenCode session. ``submit``
returns as soon as the server admitted the prompt; the listener that follows
the session runs on its own task, so no network wait, model run or listener
lifetime is ever parked in a caller's job.

``resume`` is a local adapter: it reads the session's history, checks what
was admitted and whether the session went idle afterwards, and only then
continues. It does not pretend the server can restore a running turn.

``steer`` reports what the server did with the instruction: this version
admits a steer only into a running turn and otherwise queues it, and a
queued instruction is reported as queued, never as applied.
"""

from __future__ import annotations

import asyncio
import logging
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
STEP_STARTED = "session.next.step.started"
TOOL_CALLED = "session.next.tool.called"
TOOL_SUCCESS = "session.next.tool.success"
TOOL_FAILED = "session.next.tool.failed"
TEXT_DELTA = "session.next.text.delta"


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
    if event.kind in (ADMITTED, STEP_STARTED, TOOL_CALLED, TOOL_SUCCESS, TEXT_DELTA):
        return True
    if event.kind == STATUS:
        status = event.data.get("status")
        return isinstance(status, dict) and status.get("type") == "busy"
    return False


class OpenCodeBackend:
    def __init__(self, client: OpenCodeClient, *, max_events: int = DEFAULT_MAX_EVENTS):
        self.client = client
        self.max_events = max_events
        self._tasks: dict[str, TaskState] = {}
        self._task_seq = 0

    # ------------------------------------------------------------------ submit
    async def submit(self, text: str, *, task_id: str | None = None, title: str | None = None) -> dict:
        """Create the task's session, subscribe to its events, admit the
        prompt and return. The reply is followed by the background listener."""
        if not text.strip():
            raise ValueError("submit needs text")
        task_id = task_id or self._next_task_id()
        if task_id in self._tasks:
            raise ValueError(f"task {task_id} already has a session")
        session = await self.client.create_session(title=title or f"Aivela task {task_id}")
        session_id = session.get("id")
        if not isinstance(session_id, str) or not session_id.startswith("ses_"):
            raise OpenCodeError(f"create_session: no session id in {str(session)[:200]}")
        state = TaskState(task_id=task_id, session_id=session_id)
        state.events = deque(maxlen=self.max_events)
        state.stream = SessionEvents(self.client, session_id, max_events=self.max_events)
        self._tasks[task_id] = state
        try:
            # Subscribed before the prompt exists: the first event is not lost.
            await state.stream.open()
            admitted = await self.client.prompt(session_id, text, delivery="steer", resume=False)
        except BaseException:
            await state.stream.aclose()
            self._tasks.pop(task_id, None)
            raise
        state.admitted.append(admitted)
        state.status = "running"
        state.listener = asyncio.create_task(self._listen(state))
        return {
            "task_id": task_id,
            "session_id": session_id,
            "message_id": admitted.get("id"),
            "admitted_seq": admitted.get("admittedSeq"),
            "delivery": admitted.get("delivery"),
            "status": state.status,
        }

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
                elif event.kind == IDLE and state.admitted:
                    await self._finish(state, "done")
                elif event.kind == ERROR:
                    await self._finish(state, "failed", {"error": "the session reported an error"})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the listener must never take the app down
            state.errors.append(f"{type(exc).__name__}: {exc}"[:200])
            await self._finish(state, "unknown")
            return
        # The stream ended (server restart, network): what came after the
        # last event is in history, and only history can say how it ended.
        if not state.completion.is_set():
            try:
                missed = await stream.resync()
            except OpenCodeError as exc:
                state.errors.append(str(exc)[:200])
                await self._finish(state, "unknown")
                return
            for event in missed:
                await self._append(state, event)
            idle_after_prompt = any(e.kind == IDLE for e in missed) if missed else False
            if idle_after_prompt:
                await self._finish(state, "done")
            else:
                await self._finish(state, "unknown")

    async def _append(self, state: TaskState, event: NormalizedEvent) -> None:
        state.events.append(event)
        async with state.changed:
            state.changed.notify_all()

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
        listeners = [s.listener for s in self._tasks.values() if s.listener is not None]
        if listeners:
            await asyncio.gather(*listeners, return_exceptions=True)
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
        reported as queued, so the UI can say "pending", not "updated"."""
        state = self._state(task_id)
        if not text.strip():
            raise ValueError("steer needs text")
        if state.completion.is_set():
            raise OpenCodeError(f"task {task_id} is not running")
        try:
            result = await self.client.prompt(state.session_id, text, delivery="steer", resume=False)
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
        await self.client.interrupt(state.session_id)
        if not state.completion.is_set():
            await self._finish(state, "interrupted", {"status": "interrupted"})
        return {"task_id": task_id, "status": state.status}

    # ------------------------------------------------------------------ resume
    async def resume(self, task_id: str) -> dict:
        """Local resume: read the history, verify the session, and continue
        only when the last admitted prompt never reached idle. When the
        session is still working, or already finished, nothing is sent."""
        state = self._state(task_id)
        history = await self.client.history(state.session_id)
        events = [e for e in history if isinstance(e, dict)]
        foreign = [e for e in events if isinstance(e.get("durable"), dict) and e["durable"].get("aggregateID") not in (None, state.session_id)]
        if foreign:
            raise OpenCodeError(f"history of task {task_id} names another session")
        try:
            server_status = await self.client.status()
        except OpenCodeError as exc:
            raise OpenCodeError(f"cannot resume while the server is unreachable: {exc}") from exc
        entry = server_status.get(state.session_id)
        if isinstance(entry, dict) and entry.get("type") == "busy":
            state.status = "running"
            return {"task_id": task_id, "status": "running", "resumed": False}
        admitted = [e for e in events if e.get("type") == ADMITTED]
        idles = [e for e in events if e.get("type") == IDLE]
        if not admitted:
            return {"task_id": task_id, "status": state.status, "resumed": False, "reason": "nothing was admitted"}
        last_admit = admitted[-1]
        last_admit_seq = (last_admit.get("durable") or {}).get("seq") or 0
        idle_after = [e for e in idles if ((e.get("durable") or {}).get("seq") or 0) > last_admit_seq]
        if idle_after:
            await self._finish(state, "done")
            return {"task_id": task_id, "status": "done", "resumed": False, "reason": "already finished"}
        if last_admit.get("data", {}).get("delivery") == "queue":
            return {"task_id": task_id, "status": "queued", "resumed": False, "reason": "still queued"}
        prompt = last_admit.get("data", {}).get("prompt") or {}
        text = prompt.get("text") if isinstance(prompt, dict) else None
        if not isinstance(text, str) or not text.strip():
            return {"task_id": task_id, "status": "unknown", "resumed": False, "reason": "no prompt to resume"}
        # The admitted prompt never finished: send it again as a new prompt
        # in the same session. This is a fresh turn, not a restored one; the
        # caller is told so. A fresh subscription is opened first, so the
        # events of the resumed turn are followed from the start.
        stream = SessionEvents(self.client, state.session_id, max_events=self.max_events)
        try:
            await stream.open()
            result = await self.client.prompt(state.session_id, text, delivery="steer", resume=True)
        except BaseException:
            await stream.aclose()
            raise
        old_stream = state.stream
        state.stream = stream
        if old_stream is not None:
            await old_stream.aclose()
        state.admitted.append(result)
        state.status = "running"
        state.revision += 1
        state.completion_notified = False
        state.completion = asyncio.Event()
        state.listener = asyncio.create_task(self._listen(state))
        return {
            "task_id": task_id,
            "status": "running",
            "resumed": True,
            "resumed_from": last_admit.get("data", {}).get("messageID"),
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
