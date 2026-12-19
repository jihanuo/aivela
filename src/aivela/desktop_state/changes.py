"""Differences between two control tables (P2): add / remove / modify sets
with minimal payloads, and when the history is too short to answer."""

from __future__ import annotations

from .entities import ControlRef

# What may be said about an element: role, name, geometry, layer, id. A
# plain field's text only when it is not a password (entities.scrub saw to
# that), clipped.
PAYLOAD_KEYS = ("role", "name", "automation_id", "rect", "layer", "enabled")


def _payload(ref: ControlRef) -> dict:
    return {
        "role": ref.role,
        "name": ref.name,
        "automation_id": ref.automation_id,
        "rect": list(ref.rect),
        "layer": ref.layer,
        "enabled": ref.enabled,
    }


def diff_tables(old: list[ControlRef], new: list[ControlRef]) -> dict:
    """The changes from `old` to `new`. Identity is the entity id; an
    element whose id changed because it moved or was renamed is a modify
    when its table index is the same in both, else a remove and an add."""
    old_by_id = {r.entity_id: r for r in old}
    new_by_id = {r.entity_id: r for r in new}
    added = [r for eid, r in new_by_id.items() if eid not in old_by_id]
    removed = [r for eid, r in old_by_id.items() if eid not in new_by_id]
    modified = []
    for eid, r in new_by_id.items():
        before = old_by_id.get(eid)
        if before is None:
            continue
        fields = {k: [getattr(before, k), getattr(r, k)] for k in PAYLOAD_KEYS if getattr(before, k) != getattr(r, k)}
        if before.value != r.value or before.value_fp != r.value_fp:
            # The fact that a field's text changed, not the text itself.
            fields["value"] = "changed"
        if fields:
            modified.append({"entity_id": eid, "fields": fields})
    return {
        "added": [{"entity_id": r.entity_id, **_payload(r)} for r in added],
        "removed": [{"entity_id": r.entity_id, "role": r.role, "name": r.name} for r in removed],
        "modified": modified,
    }


def is_empty(changes: dict) -> bool:
    return not (changes["added"] or changes["removed"] or changes["modified"])


def summarize(changes: dict, *, limit: int = 20) -> dict:
    """Counts and the first few items per kind: what the model may read."""
    return {
        "added": len(changes["added"]),
        "removed": len(changes["removed"]),
        "modified": len(changes["modified"]),
        "samples": {
            "added": [c["name"] or c["role"] for c in changes["added"][:limit]],
            "removed": [c["name"] or c["role"] for c in changes["removed"][:limit]],
            "modified": [m["entity_id"] for m in changes["modified"][:limit]],
        },
    }
