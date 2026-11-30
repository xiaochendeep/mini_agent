from __future__ import annotations

import json
import os
import re
from abc import ABC, abstractmethod
from pathlib import Path

from ..types import MemoryItem, utc_now_iso


def _tokenize_query(text: str) -> list[str]:
    """Extract alphanumeric words and Chinese bi-grams/chars for zero-dependency matching."""
    lowered = text.lower().strip()
    if not lowered:
        return []
    tokens: list[str] = []
    # English / numeric words
    tokens.extend(re.findall(r"[a-z0-9_]+", lowered))
    # CJK characters and 2-char shingles
    cjk_runs = re.findall(r"[\u4e00-\u9fff]+", lowered)
    for run in cjk_runs:
        if len(run) == 1:
            tokens.append(run)
        else:
            for i in range(len(run) - 1):
                tokens.append(run[i : i + 2])
            for ch in run:
                tokens.append(ch)
    # Deduplicate preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for tok in tokens:
        if tok not in seen:
            seen.add(tok)
            unique.append(tok)
    return unique


class LongTermMemory(ABC):
    """Cross-session persistent long-term memory interface."""

    @abstractmethod
    def add(
        self,
        content: str,
        category: str = "general",
        tags: list[str] | None = None,
        importance: int = 3,
        metadata: dict[str, object] | None = None,
    ) -> MemoryItem: ...

    @abstractmethod
    def search(
        self,
        query: str,
        limit: int = 5,
        category: str | None = None,
    ) -> list[MemoryItem]: ...

    @abstractmethod
    def list_all(self, category: str | None = None) -> list[MemoryItem]: ...

    @abstractmethod
    def delete(self, item_id: str) -> bool: ...

    @abstractmethod
    def clear(self) -> None: ...


class JsonLongTermMemory(LongTermMemory):
    """Zero-dependency JSON-backed long-term memory scoped by namespace."""

    def __init__(
        self,
        storage_dir: str | Path = "./memory",
        namespace: str = "default",
    ) -> None:
        self.storage_dir = Path(storage_dir)
        safe_ns = re.sub(r"[^a-zA-Z0-9._-]", "_", namespace) or "default"
        self.namespace = safe_ns
        self.file_path = self.storage_dir / f"{safe_ns}.json"
        self._items: list[MemoryItem] = []
        self._load()

    def _load(self) -> None:
        if not self.file_path.exists():
            self._items = []
            return
        try:
            raw = json.loads(self.file_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                self._items = [MemoryItem.model_validate(x) for x in raw]
            else:
                self._items = [MemoryItem.model_validate(x) for x in raw.get("items", [])]
        except Exception:
            self._items = []

    def _save(self) -> None:
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = self.file_path.with_suffix(".json.tmp")
        payload = {
            "namespace": self.namespace,
            "updated_at": utc_now_iso(),
            "items": [item.model_dump() for item in self._items],
        }
        tmp_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(tmp_path, self.file_path)

    def add(
        self,
        content: str,
        category: str = "general",
        tags: list[str] | None = None,
        importance: int = 3,
        metadata: dict[str, object] | None = None,
    ) -> MemoryItem:
        now = utc_now_iso()
        item = MemoryItem(
            content=content.strip(),
            category=category.strip() or "general",
            tags=[t.strip() for t in (tags or []) if t.strip()],
            importance=max(1, min(5, importance)),
            metadata=dict(metadata or {}),
            created_at=now,
            updated_at=now,
        )
        self._items.append(item)
        self._save()
        return item

    def search(
        self,
        query: str,
        limit: int = 5,
        category: str | None = None,
    ) -> list[MemoryItem]:
        self._load()
        candidates = [
            item
            for item in self._items
            if category is None or item.category == category
        ]
        if not query.strip():
            ranked = sorted(
                candidates,
                key=lambda x: (x.importance, x.updated_at),
                reverse=True,
            )
            return ranked[:limit]

        q_lower = query.lower().strip()
        tokens = _tokenize_query(query)
        scored: list[tuple[float, MemoryItem]] = []

        for item in candidates:
            content_l = item.content.lower()
            tags_l = [t.lower() for t in item.tags]
            cat_l = item.category.lower()

            score = 0.0
            if q_lower in content_l:
                score += 6.0
            for tok in tokens:
                if tok in content_l:
                    score += 2.0 if len(tok) > 1 else 0.6
                if any(tok in tag for tag in tags_l):
                    score += 2.5 if len(tok) > 1 else 0.8
                if tok in cat_l:
                    score += 1.5

            if score > 0:
                score += item.importance * 0.4
                scored.append((score, item))

        scored.sort(key=lambda pair: (pair[0], pair[1].updated_at), reverse=True)
        return [pair[1] for pair in scored[:limit]]

    def list_all(self, category: str | None = None) -> list[MemoryItem]:
        self._load()
        if category is None:
            return list(self._items)
        return [item for item in self._items if item.category == category]

    def delete(self, item_id: str) -> bool:
        self._load()
        before = len(self._items)
        self._items = [item for item in self._items if item.id != item_id]
        if len(self._items) != before:
            self._save()
            return True
        return False

    def clear(self) -> None:
        self._items = []
        self._save()
