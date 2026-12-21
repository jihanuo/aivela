"""Recovery (P5): what happens to a task after a restart.

The journal is the record; the backend session is the history. On start the
unfinished tasks are listed and, by default, wait for the user. A resume
restores the original session, re-binds the target, pulls the latest state
and checks the last action before anything runs again:

- evidence confirms it was done: skip it;
- confirmed not executed: run the (new) plan;
- unknown, and the action cannot be undone (send, delete, payment): stop and
  ask a human. An old confirmation is never reused.
"""

from __future__ import annotations

from dataclasses import dataclass

from .journal import TaskJournal

# Operations whose result must be known before anything else runs.
IRREVERSIBLE = ("send", "delete", "pay", "payment", "submit", "purchase", "transfer")

SKIP = "skip"
EXECUTE = "execute"
NEEDS_HUMAN = "needs_human"
OBSERVE = "observe"


def is_irreversible(operation: str) -> bool:
    op = (operation or "").lower()
    return any(word in op for word in IRREVERSIBLE)


@dataclass
class Decision:
    action: str  # skip | execute | needs_human | observe
    reason: str
    action_id: str | None = None


class Recovery:
    def __init__(self, journal: TaskJournal, backend, *, classify=None, evidence_source=None):
        self.journal = journal
        self.backend = backend
        # What counts as "cannot be undone": the default list, or the caller's.
        self.classify = classify or is_irreversible
        # Optional trusted server-side evidence reader; when omitted, a
        # backend that exposes latest_evidence/recovery_evidence/evidence is
        # asked. Evidence never comes from the desktop client's claims.
        self.evidence_source = evidence_source

    # ------------------------------------------------------------- on restart
    def mark_interrupted(self) -> list[str]:
        """First thing after a restart: what never got a result is unknown."""
        return self.journal.mark_interrupted_unknown()

    def unfinished(self) -> list[dict]:
        """The tasks to show the user. By default they wait for the user."""
        out: dict[str, dict] = {}
        for action in self.journal.unfinished():
            entry = out.setdefault(
                action["task_id"],
                {"task_id": action["task_id"], "actions": [], "session": self.journal.session(action["task_id"])},
            )
            entry["actions"].append(
                {
                    "action_id": action["action_id"],
                    "operation": action["operation"],
                    "status": action["status"],
                    "evidence": action["evidence"],
                }
            )
        return list(out.values())

    # ---------------------------------------------------------- verification
    def _latest_evidence(self, task_id: str) -> dict | None:
        """Latest trusted evidence: an injected server-side reader first, then
        a backend-provided hook. Never an untrusted client claim."""
        if self.evidence_source is not None:
            try:
                out = self.evidence_source(task_id)
            except Exception:  # noqa: BLE001 - unreadable evidence is no evidence
                return None
            return out if isinstance(out, dict) else None
        backend = self.backend
        if backend is None:
            return None
        for name in ("latest_evidence", "recovery_evidence", "evidence"):
            hook = getattr(backend, name, None)
            if not callable(hook):
                continue
            try:
                out = hook(task_id)
            except Exception:  # noqa: BLE001
                continue
            if isinstance(out, dict):
                return out
        return None

    def verify_last(self, task_id: str, evidence: dict | None = None) -> Decision:
        """Decide what to do with the last action of a task, from the
        journal and the latest trusted server/backend evidence read from the
        real target. A client-submitted claim is never passed here."""
        if evidence is None:
            evidence = self._latest_evidence(task_id)
        rows = self.journal.actions(task_id)
        if not rows:
            return Decision(EXECUTE, "no action was recorded for this task")
        last = rows[-1]
        status = last["status"]
        if status == "verified":
            return Decision(SKIP, "evidence already confirmed the last action", last["action_id"])
        if status == "succeeded":
            if evidence and evidence.get("done"):
                self.journal.mark_verified(last["action_id"], evidence)
                return Decision(SKIP, "the desktop result and the evidence agree", last["action_id"])
            if evidence and evidence.get("done") is False:
                # The desktop said it acted but the target shows otherwise:
                # not executed; a new plan may run.
                self.journal.mark_failed(last["action_id"], {"error": "evidence shows it did not happen"})
                return Decision(EXECUTE, "the target shows the action did not happen", last["action_id"])
            return Decision(OBSERVE, "the desktop answered but the target was not read yet", last["action_id"])
        if status == "prepared":
            return Decision(EXECUTE, "confirmed not executed: it never left the journal", last["action_id"])
        # executing or unknown: the result is not known.
        if self.classify(last["operation"]):
            return Decision(NEEDS_HUMAN, f"{last['operation']} cannot be undone or repeated safely", last["action_id"])
        if evidence and evidence.get("done") is True:
            self.journal.mark_verified(last["action_id"], evidence)
            return Decision(SKIP, "the target shows the action did happen", last["action_id"])
        if evidence and evidence.get("done") is False:
            self.journal.mark_failed(last["action_id"], {"error": "evidence shows it did not happen"})
            return Decision(EXECUTE, "the target shows the action did not happen", last["action_id"])
        return Decision(OBSERVE, "the last action's result is unknown: read the target first", last["action_id"])

    async def resume(
        self,
        task_id: str,
        *,
        target_ok: bool,
        evidence: dict | None = None,
        rebind=None,
        plan_ok: bool = True,
    ) -> dict:
        """Resume one unfinished task after the restart: verify the last
        action, re-bind the target, then continue only when that is safe.
        `rebind` is the caller's target re-binding (a callable); the backend
        session is restored from the journal, never from a stale handle."""
        session = self.journal.session(task_id)
        if session is None:
            return {"task_id": task_id, "resumed": False, "reason": "no session recorded for this task"}
        decision = self.verify_last(task_id, evidence)
        if decision.action == NEEDS_HUMAN:
            return {"task_id": task_id, "resumed": False, "decision": decision.action, "reason": decision.reason}
        if not target_ok:
            return {"task_id": task_id, "resumed": False, "decision": "target_changed", "reason": "the target is not the one the task was bound to"}
        if rebind is not None:
            result = rebind(task_id)
            if hasattr(result, "__await__"):
                await result
        if decision.action == SKIP:
            # The last action is settled; the rest of the plan may continue.
            backend = await self.backend.resume(task_id)
            return {"task_id": task_id, "resumed": True, "decision": SKIP, "backend": backend}
        if decision.action == OBSERVE:
            return {"task_id": task_id, "resumed": False, "decision": OBSERVE, "reason": decision.reason}
        # EXECUTE: only when the new plan is still valid for the task.
        if not plan_ok:
            return {"task_id": task_id, "resumed": False, "decision": "plan_stale", "reason": "the plan must be rebuilt for the current target"}
        backend = await self.backend.resume(task_id)
        return {"task_id": task_id, "resumed": True, "decision": EXECUTE, "backend": backend}
