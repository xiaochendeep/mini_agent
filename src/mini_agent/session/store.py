from __future__ import annotations

import os
import re
from abc import ABC, abstractmethod
from pathlib import Path

from ..types import SessionRecord


class SessionStore(ABC):
    """Abstract persistence backend for SessionRecord objects."""

    @abstractmethod
    def save(self, session: SessionRecord) -> None: ...

    @abstractmethod
    def load(self, session_id: str) -> SessionRecord | None: ...

    @abstractmethod
    def list_sessions(self) -> list[SessionRecord]: ...

    @abstractmethod
    def delete(self, session_id: str) -> bool: ...


class JsonFileSessionStore(SessionStore):
    """Atomic JSON file session persistence (<base_dir>/<session_id>.json)."""

    def __init__(self, base_dir: str | Path = "./sessions") -> None:
        self.base_dir = Path(base_dir)

    def _path_for(self, session_id: str) -> Path:
        safe_id = re.sub(r"[^a-zA-Z0-9._-]", "_", session_id).strip("._")
        if not safe_id:
            raise ValueError(f"Invalid session_id: {session_id!r}")
        return self.base_dir / f"{safe_id}.json"

    def save(self, session: SessionRecord) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        target = self._path_for(session.session_id)
        tmp_path = target.with_suffix(".json.tmp")
        tmp_path.write_text(
            session.model_dump_json(indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, target)

    def load(self, session_id: str) -> SessionRecord | None:
        path = self._path_for(session_id)
        if not path.exists():
            return None
        return SessionRecord.model_validate_json(path.read_text(encoding="utf-8"))

    def list_sessions(self) -> list[SessionRecord]:
        if not self.base_dir.exists():
            return []
        sessions: list[SessionRecord] = []
        for path in self.base_dir.glob("*.json"):
            try:
                sessions.append(
                    SessionRecord.model_validate_json(path.read_text(encoding="utf-8"))
                )
            except Exception:
                continue
        sessions.sort(key=lambda s: s.updated_at, reverse=True)
        return sessions

    def delete(self, session_id: str) -> bool:
        path = self._path_for(session_id)
        if path.exists():
            path.unlink()
            return True
        return False
