"""P5: after a restart, the journal says what was finished, what never
happened, and what must be checked by a human before anything runs again."""

import asyncio

from aivela.tasks.recovery import EXECUTE, NEEDS_HUMAN, OBSERVE, SKIP, Recovery
from aivela.tasks.journal import TaskJournal
from freefall.tasks import TaskStore


def journal_for(tmp_path):
    store = TaskStore(tmp_path / "tasks.sqlite")
    journal = TaskJournal(store.db, path=tmp_path / "tasks.sqlite")
    journal.migrate()
    return journal, store


class Backend:
    def __init__(self, latest_evidence=None):
        self.resumed = []
        self.latest_evidence = latest_evidence

    async def resume(self, task_id):
        self.resumed.append(task_id)
        return {"status": "running"}


def seed(journal, status_by_action):
    journal.bind_session("t1", "opencode", "ses_1", "running", 0)
    ids = list(status_by_action)
    for i, action_id in enumerate(ids):
        journal.record_prepared(action_id, "t1", 0, "act:type" if i == 0 else "act:send", "field", {"count": 1})
        status = status_by_action[action_id]
        if status == "succeeded":
            journal.mark_executing(action_id)
            journal.mark_succeeded(action_id, {"result_count": 1})
        elif status == "verified":
            journal.mark_executing(action_id)
            journal.mark_succeeded(action_id, {"result_count": 1})
            journal.mark_verified(action_id, {"written": 1})


def test_restart_lists_unfinished_tasks_and_marks_them_unknown(tmp_path):
    journal, store = journal_for(tmp_path)
    seed(journal, {"a1": "succeeded", "a2": "prepared"})
    unknown = journal.mark_interrupted_unknown()
    assert unknown == ["a2"]
    unfinished = Recovery(journal, Backend()).unfinished()
    assert len(unfinished) == 1 and unfinished[0]["task_id"] == "t1"
    assert [a["status"] for a in unfinished[0]["actions"]] == ["unknown"]
    assert unfinished[0]["session"]["session_id"] == "ses_1"
    store.close()


def test_the_last_action_is_decided_from_evidence_not_assumption(tmp_path):
    stores = []

    def fresh(name):
        journal, store = journal_for(tmp_path / name)
        stores.append(store)
        return journal, Recovery(journal, Backend())

    # Confirmed by evidence already: skip.
    journal, r = fresh("a")
    seed(journal, {"a1": "verified"})
    assert r.verify_last("t1").action == SKIP

    # The desktop answered but nobody read the target yet: observe.
    journal, r = fresh("b")
    seed(journal, {"a1": "succeeded"})
    assert r.verify_last("t1").action == OBSERVE

    # Evidence says it did not happen: the action is failed and may be redone.
    journal, r = fresh("c")
    seed(journal, {"a1": "succeeded"})
    d = r.verify_last("t1", {"done": False})
    assert d.action == EXECUTE and journal.action("a1")["status"] == "failed"

    # Never left the journal: confirmed not executed.
    journal, r = fresh("d")
    seed(journal, {"a1": "prepared"})
    assert r.verify_last("t1").action == EXECUTE

    # Unknown and reversible: the target decides; unknown and irreversible:
    # a human must check. Never auto-failed.
    journal, r = fresh("e")
    seed(journal, {"a1": "succeeded"})
    journal.db.execute("UPDATE action_journal SET status='unknown' WHERE action_id='a1'")
    journal.db.commit()
    assert r.verify_last("t1").action == OBSERVE
    assert r.verify_last("t1", {"done": True}).action == SKIP
    assert journal.action("a1")["status"] == "verified"

    journal, r = fresh("f")
    seed(journal, {"a1": "succeeded"})
    journal.db.execute("UPDATE action_journal SET status='unknown', operation='act:send' WHERE action_id='a1'")
    journal.db.commit()
    assert r.verify_last("t1").action == NEEDS_HUMAN
    assert journal.action("a1")["status"] == "unknown"
    for store in stores:
        store.close()


def test_resume_rebinds_and_only_continues_when_it_is_safe(tmp_path):
    async def run():
        journal, store = journal_for(tmp_path)
        backend = Backend()
        r = Recovery(journal, backend)
        seed(journal, {"a1": "succeeded"})
        # The target is not the bound one: nothing resumes.
        out = await r.resume("t1", target_ok=False, evidence={"done": True})
        assert out["resumed"] is False and out["decision"] == "target_changed" and backend.resumed == []
        # Needs a human: nothing resumes.
        journal.db.execute("UPDATE action_journal SET status='unknown', operation='act:send' WHERE action_id='a1'")
        journal.db.commit()
        out = await r.resume("t1", target_ok=True)
        assert out["resumed"] is False and out["decision"] == NEEDS_HUMAN
        # Still unknown and unread: observe, not resume.
        journal.db.execute("UPDATE action_journal SET operation='act:type' WHERE action_id='a1'")
        journal.db.commit()
        out = await r.resume("t1", target_ok=True)
        assert out["resumed"] is False and out["decision"] == OBSERVE
        # Evidence confirms it happened: rebind and continue.
        rebound = []
        out = await r.resume("t1", target_ok=True, evidence={"done": True}, rebind=lambda t: rebound.append(t))
        assert out["resumed"] is True and out["decision"] == SKIP and rebound == ["t1"]
        assert backend.resumed == ["t1"]
        # Not executed and the plan is stale: rebuild before running.
        journal.add_revision("t1", 1, {}, "why")
        journal2, store2 = journal_for(tmp_path / "b")
        seed(journal2, {"a1": "prepared"})
        r2 = Recovery(journal2, Backend())
        out = await r2.resume("t1", target_ok=True, plan_ok=False)
        assert out["resumed"] is False and out["decision"] == "plan_stale"
        out = await r2.resume("t1", target_ok=True, plan_ok=True)
        assert out["resumed"] is True and out["decision"] == EXECUTE
        # No recorded session: nothing to restore.
        out = await r2.resume("missing", target_ok=True)
        assert out["resumed"] is False and "no session" in out["reason"]
        store.close()
        store2.close()

    asyncio.run(run())


def test_verify_last_uses_backend_latest_evidence_for_unknown_results(tmp_path):
    async def run():
        journal, store = journal_for(tmp_path)
        seed(journal, {"a1": "prepared"})
        journal.mark_interrupted_unknown()
        assert journal.action("a1")["status"] == "unknown"
        # No backend evidence: unknown and reversible -> observe, not resume.
        backend = Backend()
        r = Recovery(journal, backend)
        assert r.verify_last("t1").action == OBSERVE
        # The backend's latest trusted observation is used when the caller
        # (the server) has no explicit evidence; it is never a client claim.
        backend.latest_evidence = lambda task_id: {"done": True} if task_id == "t1" else None
        decision = r.verify_last("t1")
        assert decision.action == SKIP and journal.action("a1")["status"] == "verified"
        store.close()

    asyncio.run(run())
