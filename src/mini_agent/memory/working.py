from __future__ import annotations

from typing import Any

from ..types import MemoryItem, Message


class WorkingMemory:
    """Ephemeral per-run memory holding active intermediate messages, scratchpad, and run-scoped recalls."""

    def __init__(self) -> None:
        self.messages: list[Message] = []
        self.scratchpad: dict[str, Any] = {}
        self.recalled_long_term: list[MemoryItem] = []

    def append_message(self, message: Message) -> None:
        self.messages.append(message)

    def set(self, key: str, value: Any) -> None:
        self.scratchpad[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        return self.scratchpad.get(key, default)

    def delete(self, key: str) -> None:
        self.scratchpad.pop(key, None)

    def keys(self) -> list[str]:
        return list(self.scratchpad.keys())

    def snapshot(self) -> dict[str, Any]:
        return dict(self.scratchpad)

    def clear(self) -> None:
        self.messages.clear()
        self.scratchpad.clear()
        self.recalled_long_term.clear()
