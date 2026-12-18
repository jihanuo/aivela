"""What the model may see of the desktop state (P2): the authorized scope,
the current window and focus, the relevant controls, a change summary and
the necessary timestamps. No screenshot, no full input text; a visual
judgment calls `observe` separately."""

from __future__ import annotations

from . import changes as ch
from .entities import ControlRef
from .store import DesktopState

MAX_CONTROLS = 40
NAME_CHARS = 80


def _control(ref: ControlRef, *, with_value: bool) -> dict:
    out = {
        "entity_id": ref.entity_id,
        "n": ref.n,
        "role": ref.role,
        "name": (ref.name or "")[:NAME_CHARS] or None,
        "rect": list(ref.rect),
        "enabled": ref.enabled,
        "layer": ref.layer,
    }
    # A plain field's text is context only when it is not a password; the
    # entity layer already removed password values.
    if with_value and ref.value is not None:
        out["value"] = ref.value[:NAME_CHARS]
    return out


def summary_for_model(state: DesktopState, *, limit: int = MAX_CONTROLS, with_values: bool = False) -> dict:
    """The model-visible summary of the current state."""
    if not state.authorized:
        return {"status": "unavailable"}
    refs = state.refs
    # Controls on top first (dialog, menu, popover), then the focused one,
    # then the rest up to the limit.
    layered = [r for r in refs if r.layer]
    focused = [r for r in refs if state.focus == r.entity_id]
    rest = [r for r in refs if not r.layer and r.entity_id != state.focus]
    ordered = (focused + layered + rest)[:limit]
    last = state.diffs[-1] if state.diffs else None
    return {
        "status": "ok",
        "scope": {
            "app": state.scope.app.key(),
            "window": state.scope.window.key(),
            "task_id": state.scope.task_id,
            "task_revision": state.scope.task_revision,
        },
        "revision": state.desktop_revision,
        "frame_seq": state.frame_seq,
        "table_id": state.table_id,
        "window_id": state.scope.window.key(),
        "focus": state.focus,
        "controls": [_control(r, with_value=with_values) for r in ordered],
        "controls_total": len(refs),
        "changes": ch.summarize(last) if last else {"added": 0, "removed": 0, "modified": 0, "samples": {}},
        "observed_at": state.observed_at,
        "note": "call observe for anything visual; this summary carries no pixels",
    }
