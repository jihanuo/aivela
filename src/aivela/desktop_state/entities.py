"""Entity identity for one bound target (P2).

Rules (guide P2.2-2.3):

- The app is a PID plus its creation time; a restarted app is a new app.
- A window is its instance, its handle and a local lifecycle number.
- A control prefers the target window's valid UIA automation id plus its
  parent path. Without one, role, name, geometry and recent continuity are
  combined; when more than one candidate remains the answer is ``ambiguous``
  and the caller must observe again. Nothing is ever auto-picked.
- The table's ``#n`` index is valid only inside that table. A long-lived
  ``entity_id`` must be resolved against the CURRENT table before every
  execution: an old table, a target change, a wrong focus or a stale
  observation all force re-location, and an old coordinate is never retried.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

# What a control may be called by, in priority order.
NAME_KEYS = ("title", "label", "placeholder", "id", "value", "help", "ancestor")
TEXT_FIELD_ROLES = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "field", "textbox"}
PASSWORD_HINTS = ("password", "passwd", "密码", "パスワード", "mot de passe")


def is_password_like(element: dict) -> bool:
    """The client never sends password fields; this is the second fence. A
    field whose id, title, label or placeholder says password is treated as
    one, and its value is never kept."""
    for key in ("id", "title", "label", "placeholder", "help", "ancestor"):
        value = element.get(key)
        if isinstance(value, str) and any(hint in value.lower() for hint in PASSWORD_HINTS):
            return True
    return bool(element.get("secure")) or bool(element.get("is_password"))


def name_of(element: dict) -> str | None:
    for key in NAME_KEYS:
        value = element.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:200]
    return None


@dataclass(frozen=True)
class AppIdentity:
    pid: int
    start_time: int

    def key(self) -> str:
        return f"{self.pid}:{self.start_time}"


@dataclass(frozen=True)
class WindowIdentity:
    instance: str
    hwnd: int
    lifecycle: int

    def key(self) -> str:
        return f"{self.instance}:{self.hwnd}:{self.lifecycle}"


@dataclass
class ControlRef:
    entity_id: str
    table_id: str
    n: int | None
    role: str
    name: str | None
    automation_id: str | None
    parent_path: str
    rect: tuple[int, int, int, int]
    # The plain text of a non-password field, clipped; never a password.
    value: str | None = None
    # A fingerprint of a password field's text: enough to see that it
    # changed, never enough to read it.
    value_fp: str | None = None
    enabled: bool | None = None
    layer: str | None = None


@dataclass
class Resolution:
    status: str  # found | ambiguous | gone | stale_table | stale_observation
    ref: ControlRef | None = None
    candidates: list[ControlRef] = field(default_factory=list)
    reason: str = ""


def parent_path_of(element: dict) -> str:
    """The parent path as the table gives it: `ancestor`, else the dialog
    title, else the window. A stable string, not a coordinate."""
    for key in ("path", "ancestor", "dialog"):
        value = element.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:200]
    return ""


def scrub(element: dict) -> dict:
    """Only what the state may hold: a password field loses its value (and
    anything under it), a plain field keeps a clipped value."""
    out = dict(element)
    role = str(element.get("role") or "")
    raw = element.get("value")
    if is_password_like(element):
        out.pop("value", None)
        out["secure"] = True
        # Keep only a fingerprint, so a change is visible without the text.
        out["value_fp"] = hashlib.sha256(str(raw or "").encode("utf-8")).hexdigest()[:16] if raw is not None else None
    elif role in TEXT_FIELD_ROLES and isinstance(raw, str):
        out["value"] = raw[:200]
        out.pop("value_fp", None)
    else:
        out.pop("value", None)
        out.pop("value_fp", None)
    return out


def entity_id_for(element: dict) -> str:
    automation_id = element.get("id")
    role = str(element.get("role") or "")
    path = parent_path_of(element)
    if isinstance(automation_id, str) and automation_id.strip():
        return f"{path}|{role}#{automation_id.strip()}"
    # No automation id: role, name and geometry, which the next table must
    # match for the identity to survive.
    name = name_of(element) or ""
    x, y, w, h = (element.get(k, 0) for k in ("x", "y", "w", "h"))
    return f"{path}|{role}:{name}@{x},{y},{w},{h}"


def to_ref(element: dict, table_id: str) -> ControlRef:
    clean = scrub(element)
    return ControlRef(
        entity_id=entity_id_for(clean),
        table_id=table_id,
        n=clean.get("n") if isinstance(clean.get("n"), int) else None,
        role=str(clean.get("role") or ""),
        name=name_of(clean),
        automation_id=clean.get("id") if isinstance(clean.get("id"), str) else None,
        parent_path=parent_path_of(clean),
        rect=(int(clean.get("x", 0)), int(clean.get("y", 0)), int(clean.get("w", 0)), int(clean.get("h", 0))),
        value=clean.get("value") if isinstance(clean.get("value"), str) else None,
        value_fp=clean.get("value_fp") if isinstance(clean.get("value_fp"), str) else None,
        enabled=clean.get("enabled") if isinstance(clean.get("enabled"), bool) else None,
        layer=clean.get("layer") if isinstance(clean.get("layer"), str) else None,
    )


def resolve(entity_id: str, refs: list[ControlRef], *, current_table_id: str) -> Resolution:
    """Resolve a long-lived id against the CURRENT table only."""
    matches = [r for r in refs if r.entity_id == entity_id]
    if not matches:
        return Resolution("gone", reason="the element is not in the current table")
    if any(r.table_id != current_table_id for r in matches):
        return Resolution("stale_table", reason="the reference belongs to an old table")
    if len(matches) > 1:
        return Resolution("ambiguous", candidates=matches, reason="more than one element has this identity")
    return Resolution("found", ref=matches[0])


def find(refs: list[ControlRef], *, role: str | None, name: str | None, parent: str | None) -> Resolution:
    """Find by description. Ambiguity is an answer, never a choice."""
    def match(r: ControlRef) -> bool:
        if role and r.role.lower() != role.lower():
            return False
        if name and (r.name or "").lower() != name.lower():
            return False
        if parent and parent.lower() not in r.parent_path.lower():
            return False
        return True

    hits = [r for r in refs if match(r)]
    if not hits:
        return Resolution("gone", reason="no element matches")
    if len(hits) > 1:
        # Same name in several layers: the one on top wins only when it is
        # unique; otherwise it is ambiguous.
        top = [r for r in hits if r.layer]
        if len(top) == 1:
            return Resolution("found", ref=top[0])
        return Resolution("ambiguous", candidates=hits, reason="several elements match")
    return Resolution("found", ref=hits[0])
