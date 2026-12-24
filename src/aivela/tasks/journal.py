"""Action journal and session/revision tables for Aivela tasks (P5).

Reuses the TaskStore's SQLite database: the same file, three related
tables. The existing ``tasks`` table keeps its ``active``/``queued``/``done``
constraint; Aivela's product state (paused, updating, verifying, ...) lives
in the controller and is never written into ``tasks.status``.

Rules the journal keeps:

- The migration backs the file up, runs in one transaction, records its
  version, and starting again creates nothing twice. A failed migration
  raises and leaves the old database as it was.
- Every write is one short transaction and returns before the caller does
  anything slow: a SQLite write lock never spans a network request.
- An action is ``prepared`` before it is written, ``executing`` before it is
  dispatched, ``succeeded`` when the desktop answered, ``verified`` once
  external evidence was read. A process that dies in between leaves the row
  as it was; on restart it becomes ``unknown``, never ``failed`` by
  assumption.
- Evidence is minimal and redacted: ids, counts, a state summary. Never the
  text of a field, never a password, never a screenshot.
- ``clear_local_history`` removes only these Aivela tables. It never touches
  OpenCode's own session history, which lives in the OpenCode data
  directory and is cleared there.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import time
from pathlib import Path

SCHEMA_VERSION = 1

# `tasks.status` stays untouched: these are the only states an action has.
ACTION_STATUSES = ("prepared", "executing", "succeeded", "verified", "failed", "unknown")
# What may be kept as evidence: keys the model/user never typed.
EVIDENCE_KEYS = frozenset(
    {
        "count",
        "created_ids",
        "desktop_revision",
        "done",
        "error",
        "kind",
        "result_count",
        "state",
        "table_id",
        "target",
        "task_id",
        "task_revision",
        "timeout_s",
        "window",
        "written",
        # V3 visual fallback evidence: metadata only, never raw pixels/text.
        "visual_mark_id",
        "visual_source",
        "visual_kind",
        "visual_confidence",
        "visual_capture_revision",
        "visual_coordinate_space",
        "visual_bbox",
        "visual_text_length",
    }
)
EVIDENCE_MAX_CHARS = 200

SCHEMA = (
    ("aivela_schema", "CREATE TABLE IF NOT EXISTS aivela_schema (version INTEGER NOT NULL)"),
    (
        "agent_sessions",
        """CREATE TABLE IF NOT EXISTS agent_sessions (
  task_id TEXT PRIMARY KEY,
  backend TEXT NOT NULL,
  session_id TEXT NOT NULL,
  status TEXT NOT NULL,
  revision INTEGER NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL
)""",
    ),
    (
        "agent_sessions_backend_session",
        "CREATE INDEX IF NOT EXISTS agent_sessions_backend_session ON agent_sessions(backend, session_id)",
    ),
    (
        "task_revisions",
        """CREATE TABLE IF NOT EXISTS task_revisions (
  task_id TEXT NOT NULL,
  revision INTEGER NOT NULL,
  constraints TEXT NOT NULL,
  reason TEXT NOT NULL,
  created_at REAL NOT NULL,
  PRIMARY KEY (task_id, revision)
)""",
    ),
    (
        "action_journal",
        f"""CREATE TABLE IF NOT EXISTS action_journal (
  action_id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  revision INTEGER NOT NULL,
  target_ref TEXT,
  operation TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ({", ".join(repr(s) for s in ACTION_STATUSES)})),
  evidence TEXT,
  updated_at REAL NOT NULL
)""",
    ),
    (
        "action_journal_task_time",
        "CREATE INDEX IF NOT EXISTS action_journal_task_time ON action_journal(task_id, updated_at)",
    ),
)


class JournalMigrationError(RuntimeError):
    """The migration did not apply; the old database is kept as it was."""


def sanitize_evidence(evidence: dict | None) -> str | None:
    """Only the allowed keys, only short scalars and small lists of ids."""
    if not isinstance(evidence, dict) or not evidence:
        return None
    kept: dict = {}
    for key, value in evidence.items():
        if key not in EVIDENCE_KEYS or value is None:
            continue
        if isinstance(value, bool | int | float):
            kept[key] = value
        elif isinstance(value, str):
            text = value.strip()
            if text:
                kept[key] = text[:EVIDENCE_MAX_CHARS]
        elif isinstance(value, (list, tuple)):
            items = [str(v)[:80] for v in value[:20] if isinstance(v, int | str) and str(v)]
            if items:
                kept[key] = items
    return json.dumps(kept, ensure_ascii=False, separators=(",", ":")) if kept else None


def _backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    backup = path.with_name(f"{path.name}.pre-aivela-journal.bak")
    if not backup.exists():  # the first backup shows the state before Aivela touched it
        shutil.copy2(path, backup)
    return backup


class TaskJournal:
    """The Aivela tables of one TaskStore database."""

    def __init__(self, db: sqlite3.Connection, *, path: str | Path | None = None):
        self.db = db
        self.path = Path(path) if path and str(path) != ":memory:" else None
        self.migrated = False

    # ------------------------------------------------------------- migration
    def migrate(self) -> int:
        """Apply the schema once. Safe to call on every start. Any failure
        leaves the old database as it was and the new features off."""
        try:
            version = self._version()
            if version == SCHEMA_VERSION:
                self.migrated = True
                return version
            if version is not None and version > SCHEMA_VERSION:
                raise JournalMigrationError(
                    f"the journal schema is version {version}, newer than this build's {SCHEMA_VERSION}"
                )
            backup = _backup(self.path) if self.path is not None else None
            self.db.execute("BEGIN IMMEDIATE")
            for _, statement in SCHEMA:
                self.db.execute(statement)
            self.db.execute("DELETE FROM aivela_schema")
            self.db.execute("INSERT INTO aivela_schema (version) VALUES (?)", (SCHEMA_VERSION,))
            self.db.commit()
        except JournalMigrationError:
            raise
        except Exception as exc:
            try:
                self.db.rollback()
            except Exception:  # noqa: BLE001 - the rollback must not hide the cause
                pass
            raise JournalMigrationError(f"journal migration failed, old database kept: {exc}") from exc
        self.migrated = True
        self.backup = backup
        return SCHEMA_VERSION

    def _version(self) -> int | None:
        has = self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='aivela_schema'"
        ).fetchone()
        if not has:
            return None
        row = self.db.execute("SELECT version FROM aivela_schema").fetchone()
        return int(row[0]) if row else None

    def require_migrated(self) -> None:
        if not self.migrated:
            raise JournalMigrationError("the journal is not migrated; the new features stay off")

    def flush(self) -> None:
        """Commit what is written so far. Called during shutdown, after the
        actions are recorded and before this process's own children go away,
        so a restart reads the same record the user saw."""
        try:
            self.db.commit()
        except Exception:  # noqa: BLE001 - a read-only or closed store must not hide the shutdown
            pass

    # ------------------------------------------------------------- sessions
    def bind_session(self, task_id: str, backend: str, session_id: str, status: str, revision: int = 0) -> None:
        """One task maps to one backend session (task_id is unique)."""
        self.require_migrated()
        with self.db:
            self.db.execute(
                """INSERT INTO agent_sessions (task_id, backend, session_id, status, revision, updated_at)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(task_id) DO UPDATE SET backend=excluded.backend, session_id=excluded.session_id,
                     status=excluded.status, revision=excluded.revision, updated_at=excluded.updated_at""",
                (task_id, backend, session_id, status, int(revision), time.time()),
            )

    def session(self, task_id: str) -> dict | None:
        self.require_migrated()
        r = self.db.execute(
            "SELECT task_id, backend, session_id, status, revision, updated_at FROM agent_sessions WHERE task_id=?",
            (task_id,),
        ).fetchone()
        return None if r is None else dict(zip(("task_id", "backend", "session_id", "status", "revision", "updated_at"), r, strict=True))

    def session_by_backend(self, backend: str, session_id: str) -> dict | None:
        self.require_migrated()
        r = self.db.execute(
            "SELECT task_id, backend, session_id, status, revision, updated_at FROM agent_sessions "
            "WHERE backend=? AND session_id=?",
            (backend, session_id),
        ).fetchone()
        return None if r is None else dict(zip(("task_id", "backend", "session_id", "status", "revision", "updated_at"), r, strict=True))

    # ------------------------------------------------------------ revisions
    def add_revision(self, task_id: str, revision: int, constraints: dict, reason: str) -> None:
        """A new task version with its constraints; (task, revision) is unique."""
        self.require_migrated()
        with self.db:
            self.db.execute(
                "INSERT INTO task_revisions (task_id, revision, constraints, reason, created_at) VALUES (?,?,?,?,?)",
                (task_id, int(revision), json.dumps(constraints, ensure_ascii=False, separators=(",", ":")), reason[:200], time.time()),
            )

    def revisions(self, task_id: str) -> list[dict]:
        self.require_migrated()
        rows = self.db.execute(
            "SELECT task_id, revision, constraints, reason, created_at FROM task_revisions WHERE task_id=? ORDER BY revision",
            (task_id,),
        ).fetchall()
        return [
            {
                "task_id": r[0],
                "revision": r[1],
                "constraints": json.loads(r[2]),
                "reason": r[3],
                "created_at": r[4],
            }
            for r in rows
        ]

    # -------------------------------------------------------------- actions
    def record_prepared(
        self,
        action_id: str,
        task_id: str,
        revision: int,
        operation: str,
        target_ref: str | None = None,
        evidence: dict | None = None,
    ) -> None:
        """Before anything is written: the action exists as `prepared`."""
        self.require_migrated()
        with self.db:
            self.db.execute(
                "INSERT INTO action_journal (action_id, task_id, revision, target_ref, operation, status, evidence, updated_at) "
                "VALUES (?,?,?,?,?, 'prepared', ?, ?)",
                (action_id, task_id, int(revision), target_ref, operation, sanitize_evidence(evidence), time.time()),
            )

    def _mark(self, action_id: str, status: str, evidence: dict | None, *, append: bool) -> None:
        self.require_migrated()
        with self.db:
            if evidence is None:
                # Only the status changes; what earlier steps recorded stays.
                self.db.execute(
                    "UPDATE action_journal SET status=?, updated_at=? WHERE action_id=?",
                    (status, time.time(), action_id),
                )
            elif append:
                # Later steps add facts to what the earlier steps recorded.
                row = self.db.execute("SELECT evidence FROM action_journal WHERE action_id=?", (action_id,)).fetchone()
                merged: dict = json.loads(row[0]) if row and row[0] else {}
                clean = sanitize_evidence(evidence)
                if clean:
                    merged.update(json.loads(clean))
                self.db.execute(
                    "UPDATE action_journal SET status=?, evidence=?, updated_at=? WHERE action_id=?",
                    (status, json.dumps(merged, ensure_ascii=False, separators=(",", ":")), time.time(), action_id),
                )
            else:
                self.db.execute(
                    "UPDATE action_journal SET status=?, evidence=?, updated_at=? WHERE action_id=?",
                    (status, sanitize_evidence(evidence), time.time(), action_id),
                )

    def mark_executing(self, action_id: str) -> None:
        """Right before dispatch."""
        self._mark(action_id, "executing", None, append=False)

    def mark_succeeded(self, action_id: str, evidence: dict | None = None) -> None:
        """The desktop answered with a result."""
        self._mark(action_id, "succeeded", evidence, append=True)

    def mark_verified(self, action_id: str, evidence: dict | None = None) -> None:
        """External evidence was read and matches."""
        self._mark(action_id, "verified", evidence, append=True)

    def mark_failed(self, action_id: str, evidence: dict | None = None) -> None:
        """A definite failure (refused, errored, timed out before dispatch)."""
        self._mark(action_id, "failed", evidence, append=False)

    def mark_unknown(self, action_id: str, reason: str = "interrupted") -> None:
        """The result cannot be known: never assume it failed."""
        self._mark(action_id, "unknown", {"error": reason}, append=False)

    def mark_interrupted_unknown(self, task_id: str | None = None) -> list[str]:
        """On restart: what never got its result is unknown, not failed."""
        self.require_migrated()
        with self.db:
            if task_id is None:
                rows = self.db.execute(
                    "SELECT action_id FROM action_journal WHERE status IN ('prepared','executing')"
                ).fetchall()
                self.db.execute(
                    "UPDATE action_journal SET status='unknown', evidence=?, updated_at=? "
                    "WHERE status IN ('prepared','executing')",
                    (json.dumps({"error": "interrupted"}), time.time()),
                )
            else:
                rows = self.db.execute(
                    "SELECT action_id FROM action_journal WHERE task_id=? AND status IN ('prepared','executing')",
                    (task_id,),
                ).fetchall()
                self.db.execute(
                    "UPDATE action_journal SET status='unknown', evidence=?, updated_at=? "
                    "WHERE task_id=? AND status IN ('prepared','executing')",
                    (json.dumps({"error": "interrupted"}), time.time(), task_id),
                )
        return [r[0] for r in rows]

    def action(self, action_id: str) -> dict | None:
        self.require_migrated()
        r = self.db.execute(
            "SELECT action_id, task_id, revision, target_ref, operation, status, evidence, updated_at "
            "FROM action_journal WHERE action_id=?",
            (action_id,),
        ).fetchone()
        return self._action(r) if r else None

    def actions(self, task_id: str | None = None, status: str | None = None) -> list[dict]:
        self.require_migrated()
        query = (
            "SELECT action_id, task_id, revision, target_ref, operation, status, evidence, updated_at "
            "FROM action_journal"
        )
        clauses, args = [], []
        if task_id is not None:
            clauses.append("task_id=?")
            args.append(task_id)
        if status is not None:
            clauses.append("status=?")
            args.append(status)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY updated_at, action_id"
        return [self._action(r) for r in self.db.execute(query, args).fetchall()]

    def unfinished(self, task_id: str | None = None) -> list[dict]:
        """Actions whose result is not known yet (prepared, executing, unknown)."""
        self.require_migrated()
        query = (
            "SELECT action_id, task_id, revision, target_ref, operation, status, evidence, updated_at "
            "FROM action_journal WHERE status IN ('prepared','executing','unknown')"
        )
        args: list = []
        if task_id is not None:
            query += " AND task_id=?"
            args.append(task_id)
        query += " ORDER BY updated_at, action_id"
        return [self._action(r) for r in self.db.execute(query, args).fetchall()]

    @staticmethod
    def _action(r) -> dict:
        keys = ("action_id", "task_id", "revision", "target_ref", "operation", "status", "evidence", "updated_at")
        d = dict(zip(keys, r, strict=True))
        d["evidence"] = json.loads(d["evidence"]) if d["evidence"] else None
        return d

    # ----------------------------------------------------------------- clear
    def clear_local_history(self, task_id: str | None = None) -> dict:
        """Clear Aivela's local records: the action journal, the session
        bindings and the task revisions of one task, or of every task.
        Freefall's own task list (`tasks`, `notes`, `history`) and
        OpenCode's session history are not touched: they have their own
        clearing paths."""
        self.require_migrated()
        with self.db:
            if task_id is None:
                counts = {
                    "action_journal": self.db.execute("SELECT COUNT(*) FROM action_journal").fetchone()[0],
                    "agent_sessions": self.db.execute("SELECT COUNT(*) FROM agent_sessions").fetchone()[0],
                    "task_revisions": self.db.execute("SELECT COUNT(*) FROM task_revisions").fetchone()[0],
                }
                self.db.execute("DELETE FROM action_journal")
                self.db.execute("DELETE FROM agent_sessions")
                self.db.execute("DELETE FROM task_revisions")
            else:
                counts = {
                    "action_journal": self.db.execute(
                        "SELECT COUNT(*) FROM action_journal WHERE task_id=?", (task_id,)
                    ).fetchone()[0],
                    "agent_sessions": self.db.execute(
                        "SELECT COUNT(*) FROM agent_sessions WHERE task_id=?", (task_id,)
                    ).fetchone()[0],
                    "task_revisions": self.db.execute(
                        "SELECT COUNT(*) FROM task_revisions WHERE task_id=?", (task_id,)
                    ).fetchone()[0],
                }
                for table in ("action_journal", "agent_sessions", "task_revisions"):
                    self.db.execute(f"DELETE FROM {table} WHERE task_id=?", (task_id,))
        return counts


def open_journal(store, *, migrate: bool = True) -> TaskJournal:
    """The journal of a Freefall ``TaskStore`` (its connection and file)."""
    journal = TaskJournal(store.db, path=getattr(store, "path", None))
    if migrate:
        journal.migrate()
    return journal
