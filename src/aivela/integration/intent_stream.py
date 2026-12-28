"""Ephemeral, local target previews. No tool, driver or task submission API."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from uuid import uuid4


_RETRACT = re.compile(r"别|不|取消|暂停|等等|等一下|停|改成|换成|重来|\b(?:not|no|instead|wait|stop|cancel)\b", re.I)
_DEICTIC = re.compile(r"这个|这里|这列|这行|\b(?:this|here)\b", re.I)
_STABLE_NS = 160_000_000
_MAX_AGE_NS = 2_500_000_000


def candidate(window, text, reference):
    """Only use the held structured observation. Never speak or log names."""
    if _RETRACT.search(text):
        return None
    deictic = _DEICTIC.search(text)
    if deictic and not reference:
        return None
    matches = []
    for eid, entity in window.entities.items():
        if deictic:
            if eid != reference:
                continue
        else:
            name = (entity.name or "").strip().casefold()
            if not 2 <= len(name) <= 64 or name not in text:
                continue
            if name.isascii() and not re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text):
                continue
        if (entity.secure or entity.ambiguous or entity.enabled is False
                or not entity.frame or not entity.fingerprint):
            return None
        matches.append((eid, entity.fingerprint, tuple(entity.frame)))
        if len(matches) > 1:
            return None
    return matches[0] if matches else None


@dataclass
class IntentStream:
    annotation_id: str = field(default_factory=lambda: "rt-preview-" + uuid4().hex)
    target: tuple | None = None
    first_ns: int = 0
    previous: str = field(default="", repr=False)
    corroborated: bool = False
    visible: bool = False
    shown_ns: int = 0

    def clear(self, hub):
        self.target = None
        self.previous = ""
        self.corroborated = False
        self.shown_ns = 0
        if self.visible:
            self.visible = False
            hub.annotation_remove(self.annotation_id, reason="utterance changed")

    def update(self, gateway, request, window_id, text, reference):
        hub = gateway.presentation
        window = gateway.env.windows.get(window_id)
        now = time.monotonic_ns()
        if (not window or window.status != "fresh" or not window.is_on_screen or window.minimized
                or not 0 <= now - window.observed_at_ns <= _MAX_AGE_NS):
            return self.clear(hub)
        text = text.strip().casefold()
        hit = candidate(window, text, reference)
        if not hit:
            return self.clear(hub)
        target = (window_id, window.state_revision, hit)
        if self.target != target or not text.startswith(self.previous):
            self.clear(hub)
            self.target, self.first_ns, self.previous = target, now, text
            return
        if self.visible and now - self.shown_ns < 380_000_000:
            self.previous = text
            return
        if self.previous != text:
            self.corroborated = True
            self.previous = text
        if not self.corroborated or now - self.first_ns < _STABLE_NS:
            return
        result = hub.annotation_upsert(
            task_id=request["task_id"], task_revision=request["revision"],
            annotation_id=self.annotation_id, window_id=window_id, state_revision=window.state_revision,
            entity_id=hit[0], frame=hit[2], kind="pointer", style="info", ttl_ms=750,
        )
        if result.get("status") != "ok":
            return self.clear(hub)
        self.visible = True
        self.shown_ns = now
