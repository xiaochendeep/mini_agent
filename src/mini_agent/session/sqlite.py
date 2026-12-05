"""Transactional snapshots plus durable task/event records. Legacy files stay untouched."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import sqlite3
from pathlib import Path

from .store import SessionStore
from ..types import SessionRecord, utc_now_iso


class SessionConflict(RuntimeError):
    pass


class SQLiteSessionStore(SessionStore):
    def __init__(self, directory: str | Path):
        self.base_dir = Path(directory)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.base_dir / "sessions.sqlite3"
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, payload TEXT NOT NULL, revision INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS migrations (name TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL, request_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
                    ended_at TEXT, error TEXT, UNIQUE(session_id, request_id));
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
                    event TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS events_task ON events(task_id, seq);
            ''')
        self.import_legacy()

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def import_legacy(self):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM migrations WHERE name='json-v1'").fetchone():
                return
            # Validate everything before committing. Invalid data fails startup, never silently drops it.
            for path in sorted(self.base_dir.glob("*.json")):
                record = SessionRecord.model_validate_json(path.read_text(encoding="utf-8"))
                db.execute("INSERT INTO sessions VALUES (?, ?, 1)",
                           (record.session_id, record.model_dump_json()))
            db.execute("INSERT INTO migrations VALUES ('json-v1')")

    def save(self, session: SessionRecord):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT revision FROM sessions WHERE id=?", (session.session_id,)).fetchone()
            revision = row[0] if row else 0
            if revision != session.revision:
                raise SessionConflict("Session changed; reload before updating")
            db.execute("INSERT INTO sessions VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload, revision=excluded.revision",
                       (session.session_id, session.model_dump_json(), revision + 1))
        session.revision = revision + 1

    def load(self, session_id):
        with self.connect() as db:
            row = db.execute("SELECT payload, revision FROM sessions WHERE id=?", (session_id,)).fetchone()
        if not row:
            return None
        record = SessionRecord.model_validate_json(row[0])
        record.revision = row[1]
        return record

    def list_sessions(self):
        with self.connect() as db:
            rows = db.execute("SELECT payload, revision FROM sessions").fetchall()
        result = []
        for row in rows:
            record = SessionRecord.model_validate_json(row[0])
            record.revision = row[1]
            result.append(record)
        return sorted(result, key=lambda s: s.updated_at, reverse=True)

    def delete(self, session_id):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM tasks WHERE session_id=? AND ended_at IS NULL", (session_id,)).fetchone():
                raise SessionConflict("Cancel or finish active tasks before deleting this session")
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='session_permissions'").fetchone():
                db.execute("DELETE FROM session_permissions WHERE session_id=?", (session_id,))
            db.execute("DELETE FROM events WHERE task_id IN (SELECT id FROM tasks WHERE session_id=?)", (session_id,))
            db.execute("DELETE FROM tasks WHERE session_id=?", (session_id,))
            return bool(db.execute("DELETE FROM sessions WHERE id=?", (session_id,)).rowcount)

    @contextlib.asynccontextmanager
    async def run_lock(self, session_id):
        # Inter-process lock also covers direct SDK users. Acquisition never blocks the event loop.
        import fcntl
        path = self.base_dir / (".run-" + hashlib.sha256(session_id.encode()).hexdigest() + ".lock")
        with path.open("a") as handle:
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    await asyncio.sleep(0.025)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def append_event(self, task_id, event, payload):
        with self.connect() as db:
            cursor = db.execute("INSERT INTO events(task_id,event,payload) VALUES (?,?,?)",
                                (task_id, event, json.dumps(payload, ensure_ascii=False)))
            return cursor.lastrowid

    def events(self, task_id, after=0):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM events WHERE task_id=? AND seq>? ORDER BY seq LIMIT 200", (task_id, after)).fetchall()
        return [{"seq": r["seq"], "event": r["event"], "data": json.loads(r["payload"])} for r in rows]

    def task(self, task_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return dict(row) if row else None

    def task_status(self, task_id, status, *, terminal=False, error=None):
        with self.connect() as db:
            db.execute("UPDATE tasks SET status=?, ended_at=?, error=? WHERE id=? AND ended_at IS NULL AND (status!='cancelling' OR ?)",
                       (status, utc_now_iso() if terminal else None, error, task_id, terminal))

    def recover(self):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE tasks SET status='interrupted', ended_at=?, error=? WHERE ended_at IS NULL",
                       (utc_now_iso(), "Process stopped; side effects may be unknown. Not automatically replayed."))
            rows = db.execute("SELECT id,payload FROM sessions").fetchall()
            for row in rows:
                record = SessionRecord.model_validate_json(row[1])
                changed = False
                for run in record.runs:
                    if run.status in {"running", "queued", "waiting_approval", "cancelling"}:
                        run.status = "interrupted"
                        run.ended_at = utc_now_iso()
                        run.error = "Process stopped; incomplete tool outcomes are unknown."
                        changed = True
                if changed:
                    db.execute("UPDATE sessions SET payload=?, revision=revision+1 WHERE id=?", (record.model_dump_json(), row[0]))

    def export_json(self, destination: str | Path):
        destination = Path(destination)
        destination.mkdir(parents=True, exist_ok=False)
        for record in self.list_sessions():
            # IDs are data, never filesystem paths.
            name = re.sub(r"[^a-zA-Z0-9._-]", "_", record.session_id).strip("._")
            target = destination / f"{name}.json"
            if not name or target.exists():
                raise ValueError("Session IDs cannot be exported without a filename collision")
            target.write_text(record.model_dump_json(indent=2), encoding="utf-8")
