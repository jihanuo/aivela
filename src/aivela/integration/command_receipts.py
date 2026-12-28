"""Session-local UI command correlation, independent of transport request IDs."""
from __future__ import annotations

import hashlib
import json
import re
from collections import OrderedDict

from ..tasks.actions import ActionRefused


# Bound retained results and the lifetime replay set independently. Do not
# evict live commands, or forget that an evicted command was already sent.
MAX_RESULTS = 128
MAX_IDS = 8192
PENDING = {"received", "applying", "queued", "blocked", "unknown"}


class CommandReceipts:
    """One owner generation, shared by its session and control endpoint.

    Methods do not await. Registration, lookup and updates are atomic on the
    owner's event loop. Keep no instruction text or raw server errors here.
    """

    def __init__(self):
        self._seen: dict[str, bytes] = {}
        self._rows: OrderedDict[str, dict] = OrderedDict()

    def begin(self, cid, intent: str, payload: dict) -> dict | None:
        if not isinstance(cid, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", cid):
            raise ActionRefused("invalid command_id")
        encoded = json.dumps([intent, payload], sort_keys=True, separators=(",", ":")).encode()
        fingerprint = hashlib.sha256(encoded).digest()
        if cid in self._seen:
            if self._seen[cid] != fingerprint:
                raise ActionRefused("command_id already used for a different command")
            if cid not in self._rows:
                raise ActionRefused("receipt expired; check the task before proceeding")
            return dict(self._rows[cid])
        if len(self._seen) >= MAX_IDS:
            raise ActionRefused("command limit reached; start a new session")
        if len(self._rows) >= MAX_RESULTS:
            for key, row in self._rows.items():
                if row["outcome"] not in PENDING:
                    del self._rows[key]
                    break
            else:
                raise ActionRefused("too many unresolved commands")
        self._seen[cid] = fingerprint
        self._rows[cid] = {"command_id": cid, "intent": intent, "outcome": "received"}
        return None

    def set(self, cid, outcome: str, **fields) -> dict:
        row = self._rows.get(cid)
        if row is None:
            return {}
        row["outcome"] = outcome
        row.pop("error", None)
        for name in ("task_id", "revision", "phase", "queue_id", "error"):
            if fields.get(name) is not None:
                row[name] = fields[name]
        self._rows.move_to_end(cid)
        return dict(row)

    def snapshot(self) -> list[dict]:
        return [dict(row) for row in self._rows.values()]

    def resolve(self, states: dict) -> None:
        """A later trusted controller transition can settle a pending steer."""
        for row in self.snapshot():
            if row["outcome"] != "applying":
                continue
            state = states.get(row.get("task_id"))
            if state is None:
                continue
            phase = state.status
            if row.get("revision") != state.revision or phase in {"stopped", "cancelled", "failed", "done"}:
                outcome = "superseded"
            elif row["intent"] == "revise" and phase in ("running", "paused") and getattr(state, "plan_confirmed", False):
                outcome = "applied"
            elif row["intent"] == "revise" and phase == "paused":
                outcome = "rejected"
            elif row["intent"] == "pause" and phase == "paused":
                outcome = "applied"
            else:
                continue
            self.set(row["command_id"], outcome, phase=phase)
