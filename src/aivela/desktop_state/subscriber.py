"""The one bridge from Freefall's element tables to ``DesktopState`` (R1).

The public ``freefall.elements.ElementStore`` announces every accepted table
through ``TableSubscriber.on_table``. Aivela's structured desktop view is a
different shape (numbered controls, bounded diffs, entity identity), and this
module is the only place that translates between them: the bootstrap attaches
the subscriber, the store calls it, and nothing else maps an ``ElementTable``.

The subscriber never raises into the capture path: the public store logs and
drops a failing listener, so a state bug cannot take the desktop session down.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Mapping

from .entities import AppIdentity, WindowIdentity
from .store import DesktopState, Scope

log = logging.getLogger("aivela.desktop_state.subscriber")


def element_table_payload(table: Any) -> dict:
    """The normalized control table for one ``ElementTable``.

    ``ElementTable.elements`` is keyed by the client's ``#n`` index; the state
    wants the same dictionaries as a list carrying their ``n``. Everything
    else (role, name, geometry, value, layer) is already scrubbed by the
    public parser, so this is a shape change, not a second policy.
    """
    elements = []
    for n, element in table.elements.items():
        item = dict(element)
        item["n"] = n
        elements.append(item)
    return {
        "table": str(table.table),
        "frame_seq": int(table.frame_seq),
        "frame": [int(table.width), int(table.height)],
        "elements": elements,
        "truncated": bool(getattr(table, "truncated", False)),
    }


def scope_from_info(info: Scope | Mapping[str, Any] | None) -> Scope | None:
    """Accept a ``Scope`` or the app's capture description and return a Scope.

    The mapping form keeps the Windows shell out of this package: it passes
    ``{"app": AppIdentity|{pid,start_time},
    "window": WindowIdentity|{instance,hwnd,lifecycle}, "task_id": ...}``.
    """
    if info is None:
        return None
    if isinstance(info, Scope):
        return info
    if not isinstance(info, Mapping):
        raise TypeError(f"scope must be a Scope or a mapping, not {type(info).__name__}")

    def ident(value, cls, keys):
        if value is None:
            return None
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            if cls is WindowIdentity:
                return cls(str(value["instance"]), int(value["hwnd"]), int(value["lifecycle"]))
            return cls(*[int(value[k]) for k in keys])
        raise TypeError(f"{cls.__name__} must be an instance or a mapping")

    app = ident(info.get("app"), AppIdentity, ("pid", "start_time"))
    window = ident(info.get("window"), WindowIdentity, ("instance", "hwnd", "lifecycle"))
    if app is None or window is None:
        raise ValueError("scope needs both an app and a window")
    return Scope(app, window, info.get("task_id"), int(info.get("task_revision") or 0))


class DesktopStateSubscriber:
    """A ``freefall.elements.TableSubscriber`` over one ``DesktopState``.

    The store announces a new table and every unchanged frame advance. Both
    go through ``DesktopState.ingest``: a repeated table with the same
    contents is an ``unchanged`` result that only refreshes the timestamp, and
    a late older frame is refused by the state, not here.
    """

    def __init__(self, state: DesktopState | None = None, *, scope: Scope | Mapping[str, Any] | None = None):
        self.state = state if state is not None else DesktopState()
        self.scope = scope_from_info(scope)
        if self.scope is not None:
            self.state.authorize(self.scope)

    @property
    def task_revision(self) -> int:
        return self.state.task_revision

    def set_task_revision(self, revision: int) -> None:
        """The task moved on: the next table is stamped with its version."""
        self.state.task_revision = int(revision)

    def on_table(self, table: Any) -> None:
        """Ingest one announced table. Never propagates: the capture path
        must survive a state bug."""
        try:
            payload = element_table_payload(table)
            self.state.ingest(
                payload,
                frame_seq=payload["frame_seq"],
                observed_at=time.monotonic(),
                task_revision=self.state.task_revision,
            )
        except Exception:  # noqa: BLE001 - a listener must not break the store
            log.exception("desktop state subscriber dropped a table")

    def bind(self, scope: Scope | Mapping[str, Any]) -> Scope | None:
        """Bind (or re-bind) the target the tables belong to."""
        resolved = scope_from_info(scope)
        if resolved is not None:
            self.scope = resolved
            self.state.authorize(resolved)
        return self.scope

    def update_scope(self, scope: Scope | Mapping[str, Any] | None = None, **info: Any) -> Scope | None:
        """Called by production/bootstrap when real target info arrives.

        A full ``Scope``/mapping replaces the binding; a partial ``info``
        (e.g. a new ``window`` or ``task_revision``) is merged over the
        current binding; no arguments at all revokes the target (target loss
        or authorization withdrawn) and clears every stored reference.
        """
        if scope is not None:
            return self.bind(scope)
        if not info:
            return self.revoke()
        base: dict[str, Any] = {}
        if self.scope is not None:
            base = {
                "app": self.scope.app,
                "window": self.scope.window,
                "task_id": self.scope.task_id,
                "task_revision": self.scope.task_revision,
            }
        for key in ("app", "window", "task_id", "task_revision"):
            if key in info and info[key] is not None:
                base[key] = info[key]
        return self.bind(base)

    def revoke(self) -> None:
        """The target was lost or its authorization withdrawn."""
        self.scope = None
        self.state.revoke()


__all__ = ["DesktopStateSubscriber", "element_table_payload", "scope_from_info"]
