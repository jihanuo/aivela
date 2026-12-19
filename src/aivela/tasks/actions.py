"""The action domain of task control (R2): refusals, the active-write binding
and the per-line result judgement.

This module is a leaf: it imports nothing from ``aivela`` so the controller,
the task runtime and the loopback entry can all depend on it without a cycle.
"""

from __future__ import annotations

import re
from typing import Any


class ActionRefused(RuntimeError):
    """The action was refused before anything reached the desktop."""


class StaleRevision(ActionRefused):
    """The task moved on: this action belongs to an old version."""


class OriginBusy(ActionRefused):
    """This Brain session already has an active write task: a second one
    cannot be attributed, so it is refused instead of overwriting the bind."""


class NoActiveTask(ActionRefused):
    """No active write task belongs to this call's origin. Nothing is
    attached to the newest task as a fallback."""


class ActionFailed(RuntimeError):
    """The desktop answered, but at least one requested line was denied,
    refused or errored: the action did not happen as asked."""


class ResultUnknown(ActionFailed):
    """The desktop answered incompletely or was interrupted mid-batch: the
    effect of the action cannot be known, so it is never recorded as success."""


class ActiveWriteBindings:
    """Which task an MCP origin (a Brain/app session) may write for.

    One origin has at most one active write task. The task id comes from the
    controller that started it, and the revision is the one that start (or a
    trusted modification) recorded — never a revision the model sent. A late
    request after the task ended finds no binding and is refused; it is never
    attached to whatever task happens to be newest.
    """

    def __init__(self) -> None:
        self._by_origin: dict[str, str] = {}
        self._revision: dict[str, int] = {}

    def bind(self, origin: str, task_id: str, revision: int = 0) -> None:
        if not isinstance(origin, str) or not origin:
            raise ValueError("an active-write origin must be a non-empty session id")
        current = self._by_origin.get(origin)
        if current is not None and current != task_id:
            raise OriginBusy(f"the Brain session {origin} already has an active write task ({current})")
        self._by_origin[origin] = task_id
        self._revision[task_id] = int(revision)

    def release(self, task_id: str) -> None:
        """Forget a task's binding (it ended). Origins bound to it are free."""
        self._by_origin = {o: t for o, t in self._by_origin.items() if t != task_id}
        self._revision.pop(task_id, None)

    def busy(self, origin: str) -> bool:
        return self._by_origin.get(origin) is not None

    def active(self, origin: str) -> tuple[str, int] | None:
        task_id = self._by_origin.get(origin)
        if task_id is None:
            return None
        return task_id, self._revision.get(task_id, 0)


# Freefall answers one line per requested command as ``<command> (<status>)``.
# A line without a status, or a batch that answered fewer lines than it asked,
# cannot be counted as success.
_LINE_STATUS = re.compile(r"\([^()]*\)\s*$")
_FAILURE_MARKERS = ("(error:", "(denied:", "(refused:")
_UNKNOWN_MARKERS = ("(skipped:", "(not drawn:", "(interrupted")


def classify_action_result(result: Any, expected_lines: int) -> tuple[str, list[str]]:
    """Classify the per-line result of one act batch.

    Returns ``(status, problems)`` where status is ``succeeded``, ``failed``
    or ``unknown``. Only a list of answered lines whose every line carries a
    status and whose count matches the request is a success; a denial, refusal
    or error is a failure; an interruption, a skipped line, a missing status or
    a short batch is unknown. Non-list results (older act callbacks) keep the
    previous contract and count as succeeded.
    """
    if not isinstance(result, list):
        return "succeeded", []
    failures: list[str] = []
    unknowns: list[str] = []
    for line in result:
        if not isinstance(line, str):
            unknowns.append("a result line was not text")
            continue
        lowered = line.lower()
        if any(marker in lowered for marker in _FAILURE_MARKERS):
            failures.append(line)
        elif any(marker in lowered for marker in _UNKNOWN_MARKERS):
            unknowns.append(line)
        elif not _LINE_STATUS.search(line):
            unknowns.append(line)
    if len(result) < expected_lines:
        unknowns.append(f"the desktop answered {len(result)} of {expected_lines} lines")
    if failures:
        return "failed", failures
    if unknowns:
        return "unknown", unknowns
    return "succeeded", []


__all__ = [
    "ActionFailed",
    "ActionRefused",
    "ActiveWriteBindings",
    "NoActiveTask",
    "OriginBusy",
    "ResultUnknown",
    "StaleRevision",
    "classify_action_result",
]
