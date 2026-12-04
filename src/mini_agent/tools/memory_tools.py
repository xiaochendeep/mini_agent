from __future__ import annotations

from typing import TYPE_CHECKING

from .base import Tool, tool

if TYPE_CHECKING:
    from ..memory.long_term import LongTermMemory


def create_memory_tools(
    long_term: LongTermMemory,
    read_only: bool = False,
) -> list[Tool]:
    """Create built-in tools allowing the agent to query (and optionally write) long-term memory."""

    @tool(
        name="search_memory",
        description="Search persistent long-term memory for user preferences, facts, or prior notes.", risk="read")
    def search_memory(
        query: str,
        limit: int = 5,
        category: str | None = None,
    ) -> list[dict[str, object]]:
        items = long_term.search(query=query, limit=limit, category=category)
        return [
            {
                "id": item.id,
                "category": item.category,
                "tags": item.tags,
                "importance": item.importance,
                "content": item.content,
                "updated_at": item.updated_at,
            }
            for item in items
        ]

    tools: list[Tool] = [search_memory]

    if not read_only:

        @tool(
            name="save_memory",
            description="Save an important fact, user preference, or reusable conclusion into persistent long-term memory.", risk="write")
        def save_memory(
            content: str,
            category: str = "general",
            tags: list[str] | None = None,
            importance: int = 3,
        ) -> dict[str, object]:
            clamped = max(1, min(5, importance))
            item = long_term.add(
                content=content,
                category=category,
                tags=tags or [],
                importance=clamped,
            )
            return {
                "saved": True,
                "id": item.id,
                "category": item.category,
                "importance": item.importance,
            }

        tools.append(save_memory)

    return tools
