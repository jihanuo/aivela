"""The desktop tools the task model may call (P2). Pure functions over the
state; the MCP wiring registers them. Without a valid authorization every
one answers ``unavailable``, and after a target change nothing of the old
target can be read."""

from __future__ import annotations

import asyncio
import time

from .context import summary_for_model
from .entities import find as _find
from .entities import resolve as _resolve
from .store import DesktopState

DEFAULT_TIMEOUT_S = 10.0
POLL_S = 0.05


def desktop_get_state(state: DesktopState, scope: dict | None = None) -> dict:
    """revision, current window, focus, control summary, observation time."""
    out = summary_for_model(state)
    if out["status"] != "ok":
        return out
    if scope:
        # A narrower ask (one entity): only when that entity is current.
        entity_id = scope.get("entity_id")
        if entity_id:
            r = _resolve(entity_id, state.refs, current_table_id=state.table_id or "")
            if r.status != "found":
                return {"status": r.status, "reason": r.reason}
            out["controls"] = [c for c in out["controls"] if c["entity_id"] == entity_id]
    return out


def desktop_get_changes(state: DesktopState, since_revision: int) -> dict:
    """Add / remove / modify sets since a revision, or resync_required."""
    return state.changes_since(since_revision)


def desktop_find_element(state: DesktopState, role: str | None, name: str | None, parent: str | None = None) -> dict:
    """Candidates with the table version. Ambiguity is returned, never
    resolved into a click."""
    if not state.authorized:
        return {"status": "unavailable"}
    found = _find(state.refs, role=role, name=name, parent=parent)
    out = {"status": found.status, "table_id": state.table_id, "revision": state.desktop_revision}
    if found.status == "found":
        out["element"] = {
            "entity_id": found.ref.entity_id,
            "n": found.ref.n,
            "role": found.ref.role,
            "name": found.ref.name,
            "rect": list(found.ref.rect),
        }
    elif found.status == "ambiguous":
        out["candidates"] = [
            {"entity_id": c.entity_id, "n": c.n, "role": c.role, "name": c.name, "layer": c.layer}
            for c in found.candidates[:10]
        ]
        out["reason"] = found.reason
    else:
        out["reason"] = found.reason
    return out


def desktop_resolve(state: DesktopState, entity_id: str) -> dict:
    """Re-resolve a long-lived id against the CURRENT table before acting."""
    if not state.authorized:
        return {"status": "unavailable"}
    r = _resolve(entity_id, state.refs, current_table_id=state.table_id or "")
    out = {"status": r.status, "table_id": state.table_id, "revision": state.desktop_revision}
    if r.status == "found":
        out["n"] = r.ref.n
        out["role"] = r.ref.role
    elif r.status == "ambiguous":
        out["candidates"] = [c.n for c in r.candidates]
    else:
        out["reason"] = r.reason
    return out


async def desktop_wait_for(
    state: DesktopState,
    condition: dict,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    cancel: asyncio.Event | None = None,
    refresh=None,
) -> dict:
    """Wait for a condition, refreshing the state meanwhile. Answers the
    latest state on a hit, or timeout / cancelled / target_lost."""
    if not state.authorized:
        return {"status": "unavailable"}
    kind = condition.get("kind") if isinstance(condition, dict) else None
    deadline = time.monotonic() + timeout_s
    while True:
        if cancel is not None and cancel.is_set():
            return {"status": "cancelled"}
        if not state.authorized or state.scope is None:
            return {"status": "target_lost"}
        hit = _check(state, kind, condition)
        if hit:
            return {"status": "ok", "state": summary_for_model(state), "condition": condition}
        if time.monotonic() >= deadline:
            return {"status": "timeout", "state": summary_for_model(state)}
        if refresh is not None:
            result = refresh()
            if asyncio.iscoroutine(result):
                await result
        await asyncio.sleep(POLL_S)


def _check(state: DesktopState, kind: str | None, condition: dict) -> bool:
    if kind == "element":
        found = _find(state.refs, role=condition.get("role"), name=condition.get("name"), parent=condition.get("parent"))
        return found.status == "found"
    if kind == "revision":
        return state.desktop_revision >= int(condition.get("revision", 0))
    if kind == "focus":
        return state.focus == condition.get("entity_id")
    if kind == "table":
        return state.table_id == condition.get("table_id")
    return False
