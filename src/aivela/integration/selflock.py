"""Background tasks that do not lock themselves out (P1).

The public Session keeps one job at a time: ``turn_busy`` looks at
``Session.job`` and the act branch calls ``idle``. A whole OpenCode session
parked in ``Session.job`` would make its own MCP call answer ``busy``. So a
background task never lives there: it lives in this table, and only the
moment it really acts goes through the caller's ``act`` callable, which is
the original path — the acting lock, the safety checks, ``fresh`` and the
brain's raw call. The user-takeover logic and the ``idle`` check stay as
they are; nothing here bypasses them.

Writes are serialized per task and one desktop writer runs at a time. Task
id, authorization scope and revision come from the trusted adapter (the
caller), never from the model.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..tasks.actions import (
    ActionFailed,
    ActionRefused,
    ActiveWriteBindings,
    NoActiveTask,
    OriginBusy,
    ResultUnknown,
    StaleRevision,
    classify_action_result,
)
from ..tasks.journal import TaskJournal

# Re-exported for the callers that have always imported them from here.
__all__ = [
    "ActionFailed",
    "ActionRefused",
    "ActiveWriteBindings",
    "NoActiveTask",
    "OriginBusy",
    "ResultUnknown",
    "StaleRevision",
    "TaskRuntime",
    "classify_action_result",
    "session_act",
]


@dataclass
class RuntimeTask:
    task_id: str
    session_id: str
    revision: int = 0
    scope: dict = field(default_factory=dict)
    status: str = "running"  # running | paused | done | cancelled


class TaskRuntime:
    """The independent task table and the one desktop-write lane."""

    def __init__(
        self,
        *,
        act: Callable[[list[str]], Awaitable[Any]],
        journal: TaskJournal | None = None,
        authorize: Callable[[str, int], bool] | None = None,
        check_version: Callable[[str, int], bool] | None = None,
        on_action: Callable[[str, str], None] | None = None,
    ):
        # `act` is the only door to the desktop: the caller wraps the
        # Session's act path (acting lock, safety, fresh, brain raw call).
        self.act = act
        self.journal = journal
        self.authorize = authorize or (lambda task_id, revision: True)
        self.check_version = check_version or (lambda task_id, revision: True)
        self.on_action = on_action
        self.tasks: dict[str, RuntimeTask] = {}
        self._task_locks: dict[str, asyncio.Lock] = {}
        self._writer = asyncio.Lock()
        self.active_writer: str | None = None

    # ------------------------------------------------------------------ table
    def register(self, task_id: str, session_id: str, *, revision: int = 0, scope: dict | None = None) -> RuntimeTask:
        """Bind a task to its backend session; one task, one session."""
        if task_id in self.tasks:
            raise ValueError(f"task {task_id} is already registered")
        task = RuntimeTask(task_id, session_id, revision, dict(scope or {}))
        self.tasks[task_id] = task
        self._task_locks[task_id] = asyncio.Lock()
        return task

    def adopt(self, task_id: str, session_id: str, *, revision: int = 0, scope: dict | None = None) -> RuntimeTask:
        """Bind a task that another creator already submitted, without
        creating a second session. The one-creator rule stays: an existing
        binding for a different session is refused."""
        existing = self.tasks.get(task_id)
        if existing is not None:
            if existing.session_id != session_id:
                raise ValueError(f"task {task_id} already belongs to session {existing.session_id}")
            return existing
        return self.register(task_id, session_id, revision=revision, scope=scope)

    def get(self, task_id: str) -> RuntimeTask:
        try:
            return self.tasks[task_id]
        except KeyError:
            raise KeyError(f"unknown task {task_id}") from None

    def update(self, task_id: str, revision: int, *, status: str | None = None) -> RuntimeTask:
        """A new task version (a user modification): the old queue is void."""
        task = self.get(task_id)
        task.revision = revision
        if status is not None:
            task.status = status
        return task

    def busy(self) -> bool:
        """Is a desktop write in flight? (Reads never wait on it.)"""
        return self._writer.locked()

    # ---------------------------------------------------------------- actions
    async def run_action(
        self,
        task_id: str,
        revision: int,
        operation: str,
        lines: list[str],
        *,
        action_id: str,
        target_ref: str | None = None,
        evidence: dict | None = None,
        timeout_s: float | None = None,
    ) -> dict:
        """One real action, through every check, serialized with other
        writes. Nothing is dispatched if the task version, scope or
        authorization no longer hold."""
        task = self.get(task_id)
        if task.status != "running":
            raise ActionRefused(f"task {task_id} is {task.status}, not running")
        if task.revision != revision:
            raise StaleRevision(f"task {task_id} is at revision {task.revision}, not {revision}")
        if not self.authorize(task_id, revision):
            raise ActionRefused(f"task {task_id} is not authorized for this action")
        if not self.check_version(task_id, revision):
            raise StaleRevision(f"task {task_id} changed before its action ran")
        lock = self._task_locks[task_id]
        async with lock:  # same task: writes one after another
            async with self._writer:  # desktop: one writer at a time
                self.active_writer = task_id
                try:
                    # Checked again right before the write: the version, the
                    # authorization or the pause state may have changed while
                    # this action waited for the writer.
                    if task.status != "running":
                        raise ActionRefused(f"task {task_id} is {task.status}, not running")
                    if task.revision != revision or not self.check_version(task_id, revision):
                        raise StaleRevision(f"task {task_id} changed before its action ran")
                    if not self.authorize(task_id, revision):
                        raise ActionRefused(f"task {task_id} lost its authorization")
                    if self.journal is not None:
                        self.journal.record_prepared(action_id, task_id, revision, operation, target_ref, evidence)
                        self.journal.mark_executing(action_id)
                    if self.on_action is not None:
                        self.on_action(task_id, action_id)
                    try:
                        if timeout_s is None:
                            result = await self.act(lines)
                        else:
                            result = await asyncio.wait_for(self.act(lines), timeout_s)
                    except (asyncio.CancelledError, TimeoutError):
                        # The desktop may or may not have done it: unknown,
                        # never "failed" by assumption.
                        if self.journal is not None:
                            self.journal.mark_unknown(action_id, "interrupted")
                        raise
                    except Exception as exc:
                        if self.journal is not None:
                            self.journal.mark_failed(action_id, {"error": str(exc)[:200]})
                        raise
                    # Answering is not succeeding: inspect what each line
                    # actually did. A denied, refused or failed line is a
                    # failure; an interrupted or incomplete batch is unknown.
                    status, problems = classify_action_result(result, len(lines))
                    if status == "failed":
                        if self.journal is not None:
                            self.journal.mark_failed(action_id, {"error": "; ".join(problems)[:200]})
                        raise ActionFailed(f"the desktop did not perform every line: {'; '.join(problems)[:200]}")
                    if status == "unknown":
                        reason = "; ".join(problems)[:200] or "the result is unknown"
                        if self.journal is not None:
                            self.journal.mark_unknown(action_id, reason)
                        raise ResultUnknown(reason)
                    if self.journal is not None:
                        self.journal.mark_succeeded(action_id, {"result_count": len(lines)})
                    return {"ok": True, "action_id": action_id, "result": result}
                finally:
                    self.active_writer = None


def session_act(session, *, acting_lock=None):
    """Build the `act` callable for TaskRuntime from a Freefall Session: the
    real path, with its own mutex, safety checks, fresh frame and the brain
    call. The Session's job is never used for the task itself."""

    async def act(lines: list[str]):
        # The session's idle/turn_busy checks are the caller's to keep: this
        # wrapper is what the desktop app hands in, and it calls the same
        # Session.call the app uses for a single action.
        return await session.call("act", lines=lines)

    return act
