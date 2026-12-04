"""SQLite memory retaining the existing search/ranking contract."""
import json
from pathlib import Path

from .long_term import JsonLongTermMemory
from ..session.sqlite import SQLiteSessionStore
from ..types import MemoryItem


class SQLiteLongTermMemory(JsonLongTermMemory):
    def __init__(self, storage_dir, namespace="default"):
        # Reuse connection management, not session import.
        self.storage_dir = Path(storage_dir)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.storage_dir / "memory.sqlite3"
        self.namespace = namespace
        self.file_path = self.storage_dir / f"{namespace}.json"
        self._items = []
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS memories(namespace TEXT,id TEXT,payload TEXT,PRIMARY KEY(namespace,id))")
            db.execute("CREATE TABLE IF NOT EXISTS migrations(namespace TEXT PRIMARY KEY)")
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM migrations WHERE namespace=?", (namespace,)).fetchone():
                if self.file_path.exists():
                    raw = json.loads(self.file_path.read_text(encoding="utf-8"))
                    for value in raw if isinstance(raw, list) else raw["items"]:
                        item = MemoryItem.model_validate(value)
                        db.execute("INSERT INTO memories VALUES (?,?,?)", (namespace, item.id, item.model_dump_json()))
                db.execute("INSERT INTO migrations VALUES (?)", (namespace,))

    connect = SQLiteSessionStore.connect

    def _load(self):
        with self.connect() as db:
            rows = db.execute("SELECT payload FROM memories WHERE namespace=? ORDER BY rowid", (self.namespace,)).fetchall()
        self._items = [MemoryItem.model_validate_json(row[0]) for row in rows]

    def add(self, content, category="general", tags=None, importance=3, metadata=None):
        item = MemoryItem(content=content.strip(), category=category.strip() or "general",
                          tags=[t.strip() for t in tags or [] if t.strip()], importance=max(1, min(5, importance)), metadata=metadata or {})
        with self.connect() as db:
            db.execute("INSERT INTO memories VALUES (?,?,?)", (self.namespace, item.id, item.model_dump_json()))
        return item

    def delete(self, item_id):
        with self.connect() as db:
            return bool(db.execute("DELETE FROM memories WHERE namespace=? AND id=?", (self.namespace, item_id)).rowcount)

    def clear(self):
        with self.connect() as db:
            db.execute("DELETE FROM memories WHERE namespace=?", (self.namespace,))
