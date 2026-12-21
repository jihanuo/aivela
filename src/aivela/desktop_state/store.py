"""The current state of one bound target (P2), in memory only.

What is kept: the current control table as entity refs, the current window
and focus, a bounded list of differences, and four separate counters —
screen frame ``frame_seq``, control ``table_id``, ``desktop_revision`` (up
only when the state really changed) and the task's own ``task_revision``
the caller passes in. Not kept: screenshots, the full text of an input box,
anything of another app.

A late old frame never overwrites a newer value: a table stamped with an
older frame sequence than the one already held is dropped. When the
authorization or the target changes, everything of the previous target is
cleared at once, so no tool can read it afterwards.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field

from . import changes as ch
from .entities import AppIdentity, ControlRef, WindowIdentity, to_ref

# Pending-test parameters (guide P2.1): events are merged for this long
# before the table is read again, and when no event comes the table is
# refreshed at least this often.
EVENT_MERGE_S = 0.150
FALLBACK_REFRESH_S = 3.0
DEFAULT_DIFF_HISTORY = 64


@dataclass
class Scope:
    app: AppIdentity
    window: WindowIdentity
    task_id: str | None = None
    task_revision: int = 0

    def key(self) -> tuple:
        return (self.app.key(), self.window.key(), self.task_id)


@dataclass
class DesktopState:
    max_diffs: int = DEFAULT_DIFF_HISTORY
    scope: Scope | None = None
    refs: list[ControlRef] = field(default_factory=list)
    table_id: str | None = None
    frame_seq: int = 0
    desktop_revision: int = 0
    task_revision: int = 0
    focus: str | None = None
    observed_at: float | None = None
    diffs: deque = field(default_factory=lambda: deque(maxlen=DEFAULT_DIFF_HISTORY))
    pending: bool = False
    last_event_at: float | None = None
    last_refresh_at: float | None = None
    _last_change: dict | None = None

    def __post_init__(self):
        self.diffs = deque(maxlen=self.max_diffs)

    # ----------------------------------------------------------- authorization
    @property
    def authorized(self) -> bool:
        return self.scope is not None

    def authorize(self, scope: Scope) -> bool:
        """Bind the target. A different app, window or task clears the
        previous target's cache, subscriptions and pending references."""
        if self.scope is not None and self.scope.key() != scope.key():
            self.clear()
            self.scope = scope
            self.task_revision = scope.task_revision
            return True
        self.scope = scope
        self.task_revision = scope.task_revision
        return False

    def revoke(self) -> None:
        """Target lost or unauthorized: every reference and highlight of the
        old target is cleared so nothing can match it again."""
        self.clear()
        self.scope = None
        self.task_revision = 0

    def clear(self) -> None:
        self.refs = []
        self.table_id = None
        self.frame_seq = 0
        self.desktop_revision = 0
        self.focus = None
        self.observed_at = None
        self.diffs.clear()
        self.pending = False
        self.last_event_at = None
        self.last_refresh_at = None
        self._last_change = None

    # ----------------------------------------------------------------- events
    def mark_pending(self, now: float | None = None) -> None:
        """A UIA event: only mark. The reader decides when to read."""
        self.pending = True
        self.last_event_at = time.monotonic() if now is None else now

    def take_pending(self) -> bool:
        """True once per burst: ten events in a row cause one refresh."""
        pending, self.pending = self.pending, False
        return pending

    def fallback_due(self, now: float | None = None) -> bool:
        """No event came for a while: refresh anyway."""
        if self.last_refresh_at is None:
            return self.authorized
        now = time.monotonic() if now is None else now
        return now - self.last_refresh_at >= FALLBACK_REFRESH_S

    # ---------------------------------------------------------------- ingest
    def ingest(self, table: dict, *, frame_seq: int, observed_at: float, task_revision: int | None = None) -> dict:
        """One control table from the client. Returns what changed, or
        ``{"status": ...}`` when it was refused. Requires a bound target."""
        if not self.authorized:
            return {"status": "unavailable", "reason": "no target is authorized"}
        table_id = table.get("table") if isinstance(table.get("table"), str) else None
        if not table_id:
            return {"status": "refused", "reason": "the table has no id"}
        if table.get("unchanged") is True and table_id == self.table_id:
            self.observed_at = observed_at
            return {"status": "unchanged"}
        # A late old frame: never over the newer one already held.
        if frame_seq < self.frame_seq:
            return {"status": "stale", "reason": f"frame {frame_seq} is older than {self.frame_seq}"}
        # A table that names its window must belong to the bound target: a
        # frame of another window can never be matched against this scope.
        table_window = table.get("window") or table.get("window_id")
        if isinstance(table_window, str) and table_window and self.scope is not None:
            if table_window != self.scope.window.key():
                return {"status": "refused", "reason": "the table belongs to another window"}
        elements = table.get("elements")
        elements = elements if isinstance(elements, list) else []
        refs = [to_ref(e, table_id) for e in elements if isinstance(e, dict)]
        if table_id == self.table_id and not refs:
            return {"status": "unchanged"}
        change = ch.diff_tables(self.refs, refs)
        self.refs = refs
        self.table_id = table_id
        self.frame_seq = frame_seq
        self.observed_at = observed_at
        self.last_refresh_at = time.monotonic()
        if task_revision is not None:
            self.task_revision = task_revision
        if not ch.is_empty(change):
            self.desktop_revision += 1
            self.diffs.append({"revision": self.desktop_revision, "frame_seq": frame_seq, **change})
            self._last_change = change
        return {"status": "changed" if not ch.is_empty(change) else "unchanged", "changes": change,
                "revision": self.desktop_revision}

    def set_focus(self, entity_id: str | None) -> None:
        if self.authorized and entity_id != self.focus:
            self.focus = entity_id
            self.desktop_revision += 1

    # ------------------------------------------------------------------ reads
    def current(self) -> dict:
        if not self.authorized:
            return {"status": "unavailable"}
        return {
            "status": "ok",
            "revision": self.desktop_revision,
            "frame_seq": self.frame_seq,
            "table_id": self.table_id,
            "window_id": self.scope.window.key() if self.scope else None,
            "app": self.scope.app.key() if self.scope else None,
            "focus": self.focus,
            "controls": len(self.refs),
            "observed_at": self.observed_at,
            "task_revision": self.task_revision,
        }

    def changes_since(self, since_revision: int) -> dict:
        if not self.authorized:
            return {"status": "unavailable"}
        if since_revision > self.desktop_revision:
            return {"status": "resync_required", "reason": "a newer revision was asked for than exists"}
        if self.diffs and since_revision < self.diffs[0]["revision"] - 1:
            return {"status": "resync_required", "reason": "the change history is too short for this revision"}
        if not self.diffs and since_revision < self.desktop_revision:
            return {"status": "resync_required", "reason": "the change history was cleared"}
        return {
            "status": "ok",
            "from_revision": since_revision,
            "to_revision": self.desktop_revision,
            "changes": [
                {k: v for k, v in d.items() if k in ("revision", "added", "removed", "modified")}
                for d in self.diffs
                if d["revision"] > since_revision
            ],
        }
