from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

from ..types import LLMResponseRecord, Message
from .base import LLMParams, LLMProvider

ResponseItem = LLMResponseRecord | Callable[
    [list[Message], list[dict[str, Any]] | None, LLMParams | None],
    Any,
]


class MockLLMProvider(LLMProvider):
    """Deterministic in-memory mock provider for tests and offline demos."""

    def __init__(
        self,
        responses: list[ResponseItem] | None = None,
        handler: Callable[
            [list[Message], list[dict[str, Any]] | None, LLMParams | None],
            Any,
        ]
        | None = None,
        model: str = "mock-llm",
    ) -> None:
        self.model = model
        self._responses = list(responses or [])
        self._handler = handler
        self._cursor = 0
        self.call_history: list[dict[str, Any]] = []

    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        params: LLMParams | None = None,
    ) -> LLMResponseRecord:
        self.call_history.append(
            {
                "messages": [m.model_copy(deep=True) for m in messages],
                "tools": list(tools or []),
                "params": params.model_copy(deep=True) if params else None,
            }
        )

        if self._handler is not None:
            res = self._handler(messages, tools, params)
            if inspect.isawaitable(res):
                res = await res
            return res

        if self._cursor >= len(self._responses):
            raise RuntimeError("MockLLMProvider ran out of scripted responses")

        item = self._responses[self._cursor]
        self._cursor += 1
        if callable(item):
            res = item(messages, tools, params)
            if inspect.isawaitable(res):
                res = await res
            return res
        return item.model_copy(deep=True)
