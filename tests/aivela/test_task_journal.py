"""The action journal (P5): migration, the action lifecycle, unknown on
restart, and a clearing path that leaves other histories alone."""

import json
import sqlite3

import pytest

import aivela.tasks.journal as journal_mod
from aivela.tasks.journal import SCHEMA, SCHEMA_VERSION, JournalMigrationError, TaskJournal, sanitize_evidence
from freefall.tasks import TaskStore


def file_store(tmp_path):
    store = TaskStore(tmp_path / "tasks.sqlite")
    store.path = tmp_path / "tasks.sqlite"
    return store


def journal_for(store):
    return TaskJournal(store.db, path=getattr(store, "path", None))


def test_migration_is_idempotent_and_backs_the_file_up(tmp_path):
    store = file_store(tmp_path)
    store.add("an old task")
    journal = journal_for(store)
    assert journal.migrate() == SCHEMA_VERSION
    assert journal.migrate() == SCHEMA_VERSION  # starting again creates nothing twice
    tables = {r[0] for r in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"aivela_schema", "agent_sessions", "task_revisions", "action_journal"} <= tables
    assert store.db.execute("SELECT COUNT(*) FROM aivela_schema").fetchone()[0] == 1
    backup = tmp_path / "tasks.sqlite.pre-aivela-journal.bak"
    assert backup.exists()  # the state before Aivela touched it
    old = sqlite3.connect(backup)
    try:
        old_tables = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "action_journal" not in old_tables and "tasks" in old_tables
    finally:
        old.close()
    # The old data is intact.
    assert [t.title for t in store.list()] == ["an old task"]
    store.close()


def test_a_failed_migration_keeps_the_old_database(tmp_path, monkeypatch):
    store = file_store(tmp_path)
    store.add("keep me")
    journal = journal_for(store)
    # A statement the database refuses, after the first tables were made
    # inside the same transaction: everything rolls back together.
    broken = SCHEMA[:3] + (("broken", "CREATE TABLE action_journal ("),)
    monkeypatch.setattr(journal_mod, "SCHEMA", broken)
    with pytest.raises(JournalMigrationError, match="journal migration failed"):
        journal.migrate()
    monkeypatch.undo()
    assert journal.migrated is False
    tables = {r[0] for r in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "action_journal" not in tables and "aivela_schema" not in tables
    assert [t.title for t in store.list()] == ["keep me"]
    with pytest.raises(JournalMigrationError, match="not migrated"):
        journal.record_prepared("a1", "t1", 0, "act:click")
    store.close()


def test_the_action_lifecycle_records_each_step_once(tmp_path):
    store = file_store(tmp_path)
    journal = journal_for(store)
    journal.migrate()
    journal.record_prepared("a1", "t1", 3, "act:type", target_ref="el_18", evidence={"target": "field", "count": 1})
    assert journal.action("a1")["status"] == "prepared"
    journal.mark_executing("a1")
    assert journal.action("a1")["status"] == "executing"
    journal.mark_succeeded("a1", {"result_count": 1})
    a = journal.action("a1")
    assert a["status"] == "succeeded" and a["evidence"] == {"target": "field", "count": 1, "result_count": 1}
    journal.mark_verified("a1", {"written": 3})
    assert journal.action("a1")["status"] == "verified"
    # Unknown is a deliberate state, not a failure by assumption.
    journal.record_prepared("a2", "t1", 3, "act:click")
    journal.mark_unknown("a2", "process died")
    assert journal.action("a2")["status"] == "unknown"
    assert journal.action("a2")["evidence"] == {"error": "process died"}
    assert [a["action_id"] for a in journal.actions("t1")] == ["a1", "a2"]
    assert [a["action_id"] for a in journal.unfinished("t1")] == ["a2"]
    store.close()


def test_no_write_lock_is_held_between_calls(tmp_path):
    store = file_store(tmp_path)
    journal = journal_for(store)
    journal.migrate()
    journal.record_prepared("a1", "t1", 0, "act:click")
    journal.mark_executing("a1")
    journal.bind_session("t1", "opencode", "ses_1", "running", 0)
    journal.add_revision("t1", 1, {"skip": ["type B"]}, "user asked")
    # Every call committed: a network request between two calls never waits
    # on the journal, and the journal never waits on it.
    assert store.db.in_transaction is False
    store.close()


def test_restart_marks_in_flight_actions_unknown_never_failed(tmp_path):
    store = file_store(tmp_path)
    journal = journal_for(store)
    journal.migrate()
    journal.record_prepared("a1", "t1", 0, "act:click")
    journal.mark_executing("a1")
    journal.record_prepared("a2", "t2", 0, "act:type")
    journal.record_prepared("a3", "t1", 0, "act:click")
    journal.mark_succeeded("a3", {"result_count": 1})
    unknown = journal.mark_interrupted_unknown()
    assert set(unknown) == {"a1", "a2"}
    assert {a["action_id"]: a["status"] for a in journal.actions()} == {
        "a1": "unknown",
        "a2": "unknown",
        "a3": "succeeded",
    }
    # Nothing is reported as failed: the result is simply not known.
    assert journal.actions(status="failed") == []
    store.close()


def test_sessions_and_revisions_are_unique_and_queryable(tmp_path):
    store = file_store(tmp_path)
    journal = journal_for(store)
    journal.migrate()
    journal.bind_session("t1", "opencode", "ses_abc", "running", 0)
    journal.bind_session("t1", "opencode", "ses_abc", "done", 2)  # same task, one row
    assert journal.session("t1")["status"] == "done" and journal.session("t1")["revision"] == 2
    assert journal.session_by_backend("opencode", "ses_abc")["task_id"] == "t1"
    journal.add_revision("t1", 1, {"skip": ["type B"]}, "user asked")
    journal.add_revision("t1", 2, {"skip": ["type B", "type C"]}, "user asked again")
    with pytest.raises(sqlite3.IntegrityError):
        journal.add_revision("t1", 2, {}, "duplicate")
    revs = journal.revisions("t1")
    assert [r["revision"] for r in revs] == [1, 2]
    assert revs[1]["constraints"] == {"skip": ["type B", "type C"]}
    store.close()


def test_clear_local_history_leaves_other_histories_alone(tmp_path):
    store = file_store(tmp_path)
    store.add("a freefall task")
    store.note("a freefall note")
    journal = journal_for(store)
    journal.migrate()
    journal.record_prepared("a1", "t1", 0, "act:click")
    journal.record_prepared("a2", "t2", 0, "act:click")
    journal.bind_session("t1", "opencode", "ses_1", "running")
    journal.add_revision("t1", 1, {}, "why")
    counts = journal.clear_local_history("t1")
    assert counts == {"action_journal": 1, "agent_sessions": 1, "task_revisions": 1}
    assert [a["action_id"] for a in journal.actions()] == ["a2"]
    assert journal.session("t1") is None and journal.revisions("t1") == []
    # Freefall's own tables were not touched.
    assert [t.title for t in store.list()] == ["a freefall task"]
    assert store.notes() == ["a freefall note"]
    assert journal.clear_local_history()["action_journal"] == 1
    assert journal.actions() == []
    store.close()


def test_evidence_keeps_only_short_allowed_facts():
    kept = json.loads(
        sanitize_evidence(
            {
                "count": 3,
                "created_ids": [101, 102, 103],
                "text": "what the user typed in the field",
                "password": "hunter2",
                "error": "x" * 500,
                "nested": {"a": 1},
                "empty": "",
            }
        )
    )
    assert set(kept) == {"count", "created_ids", "error"}
    assert kept["created_ids"] == ["101", "102", "103"]
    assert len(kept["error"]) == 200
    assert sanitize_evidence({"text": "only a field value"}) is None
    assert sanitize_evidence(None) is None and sanitize_evidence({}) is None


def test_an_in_memory_store_works_without_a_backup():
    store = TaskStore(":memory:")
    journal = TaskJournal(store.db)
    assert journal.migrate() == SCHEMA_VERSION
    journal.record_prepared("a1", "t1", 0, "act:click")
    assert journal.action("a1")["status"] == "prepared"
    assert journal.backup is None
    store.close()
