"""UI v1.2 desktop-state follow (contract section 12).

The floating UI highlights a control of the bound target. It does not hold a
coordinate: it holds an entity id, and this module resolves that id against
the CURRENT control table every time it is asked, so an old index or an old
pixel is never reused.

Stateless on purpose: ``resolve_all`` reads ``DesktopState`` and answers; no
timer runs here, no callback is registered and nothing is cached beyond one
throttled answer. The caller polls (``changes_since`` next to this) and gets a
fresh resolution per poll.

Coordinate space: a resolved ``rect`` is ``[x, y, w, h]`` in the *table's*
pixels — the pixels of the target window's captured frame (see
``freefall.elements.ElementTable``: "rect in the frame's pixels"), relative to
that frame. It is NOT global physical screen coordinates, and this module
never converts them. Every entry therefore carries ``"space": "table"`` and
the scope window key, so the Rust side can map it with the frame's own
mapping or decline to draw it.
"""

from __future__ import annotations

import itertools
import time
from typing import Any, Callable

from ..desktop_state.entities import resolve

DEFAULT_MIN_INTERVAL_S = 0.25

# Keys every answer carries. `status` is "upsert" or "remove": the client
# draws the rect on an upsert and clears the annotation on a remove.
ENTRY_KEYS = (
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


class EntityFollow:
    """Subscribed entity ids resolved on demand against one DesktopState."""

    def __init__(
        self,
        state,
        *,
        min_interval_s: float = DEFAULT_MIN_INTERVAL_S,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.state = state
        # The 250 ms floor the contract asks for: a caller that polls more
        # often than that gets the previous answer, not a second walk of the
        # table. Tests inject their own clock to step past it.
        self.min_interval_s = max(0.0, float(min_interval_s))
        self.clock = clock
        self._subscriptions: dict[str, dict] = {}
        self._ids = itertools.count(1)
        self._last_at: float | None = None
        self._last: list[dict] = []

    # ---------------------------------------------------------- subscriptions
    def subscribe(self, entity_id: str, task_id: str, *, label: str | None = None) -> str:
        """Remember one (entity, task) pair; the id is server-assigned."""
        if not isinstance(entity_id, str) or not entity_id.strip():
            raise ValueError("a subscription needs a non-empty entity id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("a subscription needs a task id")
        annotation_id = f"a-{next(self._ids)}"
        authorized = bool(getattr(self.state, "authorized", False)) and self.state.scope is not None
        window = self.state.scope.window.key() if authorized else None
        self._subscriptions[annotation_id] = {
            "entity_id": entity_id.strip(),
            "task_id": task_id.strip(),
            "label": label if isinstance(label, str) and label.strip() else None,
            # The target window this subscription was made on. If the bound
            # target later changes, the old annotation must be removed rather
            # than matched against the new window's controls.
            "window": window,
        }
        # A new subscription must be visible to the very next resolve.
        self._last_at = None
        return annotation_id

    def unsubscribe(self, annotation_id: str) -> bool:
        removed = self._subscriptions.pop(annotation_id, None) is not None
        if removed:
            self._last_at = None
        return removed

    def clear(self) -> None:
        self._subscriptions.clear()
        self._last_at = None
        self._last = []

    @property
    def subscriptions(self) -> dict[str, dict]:
        return dict(self._subscriptions)

    # --------------------------------------------------------------- resolve
    def resolve_all(self, now: float | None = None, *, force: bool = False) -> list[dict]:
        """Every subscription's current resolution (throttled unless forced)."""
        return self._refresh(now) if force else self._current(now)

    def resolve_task(self, task_id: str, now: float | None = None, *, force: bool = False) -> list[dict]:
        """Only the subscriptions of one task, from the same resolution."""
        entries = self._refresh(now) if force else self._current(now)
        return [entry for entry in entries if entry["task_id"] == task_id]

    def resolve_one(self, annotation_id: str, *, now: float | None = None, force: bool = False) -> dict:
        """One subscription's resolution. ``force`` skips the throttle: the
        loopback entry answers ``subscribe`` with the state as it is now."""
        entries = self._refresh(now) if force else self._current(now)
        for entry in entries:
            if entry["annotation_id"] == annotation_id:
                return dict(entry)
        # Unsubscribed between the two calls: say so rather than nothing.
        return self.removal_entry(annotation_id, reason="unsubscribed")

    def removal_entry(
        self,
        annotation_id: str,
        *,
        sub: dict | None = None,
        reason: str = "unsubscribed",
        revision: int | None = None,
        window: str | None = None,
    ) -> dict:
        """A removal in the same shape as a resolution, for an annotation
        that was unsubscribed or whose subscription disappeared."""
        sub = sub if sub is not None else self._subscriptions.get(annotation_id)
        state = self.state
        authorized = bool(getattr(state, "authorized", False)) and state.scope is not None
        if window is None and authorized:
            window = state.scope.window.key()
        if revision is None:
            revision = int(getattr(state, "desktop_revision", 0) or 0)
        return self._removal(annotation_id, sub, revision, reason, window)

    # --------------------------------------------------------------- internals
    def _current(self, now: float | None) -> list[dict]:
        at = self.clock() if now is None else float(now)
        if self._last_at is not None and at - self._last_at < self.min_interval_s:
            return [dict(entry) for entry in self._last]
        return self._refresh(at)

    def _refresh(self, now: float | None) -> list[dict]:
        at = self.clock() if now is None else float(now)
        state = self.state
        authorized = bool(getattr(state, "authorized", False)) and state.scope is not None
        window = state.scope.window.key() if authorized else None
        revision = int(getattr(state, "desktop_revision", 0) or 0)
        out: list[dict] = []
        for annotation_id, sub in self._subscriptions.items():
            if not authorized:
                out.append(self._removal(annotation_id, sub, revision, "no target authorized"))
                continue
            bound_window = sub.get("window")
            if bound_window is not None and bound_window != window:
                out.append(self._removal(annotation_id, sub, revision, "target_changed", window))
                continue
            # Only the CURRENT table counts: resolve answers gone, ambiguous,
            # stale_table or found, and only found is drawable.
            resolution = resolve(sub["entity_id"], state.refs, current_table_id=state.table_id)
            if resolution.status == "found" and resolution.ref is not None:
                ref = resolution.ref
                out.append(
                    {
                        "annotation_id": annotation_id,
                        "task_id": sub["task_id"],
                        "status": "upsert",
                        "rect": [int(ref.rect[0]), int(ref.rect[1]), int(ref.rect[2]), int(ref.rect[3])],
                        "label": ref.name or sub["label"] or "",
                        "desktop_revision": revision,
                        "space": "table",
                        "window": window,
                        "reason": "",
                    }
                )
            else:
                out.append(self._removal(annotation_id, sub, revision, resolution.status, window))
        self._last_at = at
        self._last = out
        return [dict(entry) for entry in out]

    @staticmethod
    def _removal(
        annotation_id: str,
        sub: dict | None,
        revision: int | None,
        reason: str,
        window: str | None = None,
    ) -> dict:
        sub = sub or {}
        return {
            "annotation_id": annotation_id,
            "task_id": sub.get("task_id"),
            "status": "remove",
            "rect": None,
            "label": sub.get("label"),
            "desktop_revision": revision,
            "space": "table",
            "window": window,
            "reason": reason,
        }


__all__ = ["DEFAULT_MIN_INTERVAL_S", "ENTRY_KEYS", "EntityFollow"]
