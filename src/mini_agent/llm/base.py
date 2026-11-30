from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field

from ..types import LLMResponseRecord, Message


class LLMParams(BaseModel):
    """Per-call generation parameters."""

    temperature: float | None = 0.0
    max_tokens: int | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class LLMProvider(ABC):
    """Abstract base class for model providers."""

    model: str

    @abstractmethod
    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        params: LLMParams | None = None,
    ) -> LLMResponseRecord:
        """Generate a single assistant response given messages and tool schemas."""
