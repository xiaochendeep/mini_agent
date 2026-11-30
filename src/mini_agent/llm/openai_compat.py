from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx

from ..models_catalog import CacheStrategy, resolve_model_profile
from ..types import LLMResponseRecord, Message, ToolCall, Usage
from .base import LLMParams, LLMProvider

_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class OpenAICompatibleProvider(LLMProvider):
    """Provider targeting any OpenAI-compatible /chat/completions endpoint."""

    def __init__(
        self,
        model: str,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        timeout: float = 60.0,
        max_retries: int = 2,
        retry_base_delay: float = 0.5,
        cache_strategy: CacheStrategy | None = None,
        extra_headers: dict[str, str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.retry_base_delay = retry_base_delay
        self.cache_strategy = cache_strategy or resolve_model_profile(model).cache_strategy
        self.extra_headers = extra_headers or {}
        self._transport = transport

    def _format_wire_messages(self, messages: list[Message]) -> list[dict[str, Any]]:
        wire = [m.to_openai_dict() for m in messages]
        if self.cache_strategy != "explicit_breakpoints" or not wire:
            return wire

        # Mark first system message and penultimate stable message with Anthropic-style cache_control
        indices: list[int] = []
        if wire[0].get("role") == "system" and isinstance(wire[0].get("content"), str):
            indices.append(0)
        if len(wire) >= 3 and isinstance(wire[-2].get("content"), str):
            indices.append(len(wire) - 2)

        for idx in indices:
            text = wire[idx]["content"]
            wire[idx]["content"] = [
                {
                    "type": "text",
                    "text": text,
                    "cache_control": {"type": "ephemeral"},
                }
            ]
        return wire

    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        params: LLMParams | None = None,
    ) -> LLMResponseRecord:
        effective_params = params or LLMParams()
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": self._format_wire_messages(messages),
        }
        if effective_params.temperature is not None:
            payload["temperature"] = effective_params.temperature
        if effective_params.max_tokens is not None:
            payload["max_tokens"] = effective_params.max_tokens
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if effective_params.extra:
            payload.update(effective_params.extra)

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            **self.extra_headers,
        }
        url = f"{self.base_url}/chat/completions"

        retry_count = 0
        last_error: Exception | None = None
        start_time = time.perf_counter()

        async with httpx.AsyncClient(
            timeout=self.timeout,
            transport=self._transport,
        ) as client:
            for attempt in range(self.max_retries + 1):
                try:
                    response = await client.post(url, json=payload, headers=headers)
                    if (
                        response.status_code in _RETRYABLE_STATUS_CODES
                        and attempt < self.max_retries
                    ):
                        retry_count += 1
                        await asyncio.sleep(self.retry_base_delay * (2**attempt))
                        continue
                    response.raise_for_status()
                    data = response.json()
                    latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
                    return self._parse_response(data, latency_ms, retry_count)
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_error = exc
                    if attempt < self.max_retries:
                        retry_count += 1
                        await asyncio.sleep(self.retry_base_delay * (2**attempt))
                        continue
                    raise
                except httpx.HTTPStatusError as exc:
                    last_error = exc
                    if (
                        exc.response.status_code in _RETRYABLE_STATUS_CODES
                        and attempt < self.max_retries
                    ):
                        retry_count += 1
                        await asyncio.sleep(self.retry_base_delay * (2**attempt))
                        continue
                    detail = exc.response.text[:500]
                    raise RuntimeError(
                        f"LLM HTTP {exc.response.status_code} from {url}: {detail}"
                    ) from exc

        raise RuntimeError(f"LLM request failed after retries: {last_error}")

    def _parse_response(
        self,
        data: dict[str, Any],
        latency_ms: float,
        retry_count: int,
    ) -> LLMResponseRecord:
        choices = data.get("choices") or []
        if not choices:
            raise ValueError(f"Invalid LLM response (missing choices): {data}")

        choice = choices[0]
        msg = choice.get("message") or {}
        content = msg.get("content") or ""
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") if isinstance(part, dict) else str(part)
                for part in content
            )

        reasoning_content = msg.get("reasoning_content") or msg.get("reasoning")
        raw_tool_calls = msg.get("tool_calls") or []
        parsed_tool_calls: list[ToolCall] = []

        for idx, tc in enumerate(raw_tool_calls):
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments")
            if raw_args is None:
                raw_args_str = "{}"
            elif isinstance(raw_args, str):
                raw_args_str = raw_args
            else:
                raw_args_str = json.dumps(raw_args, ensure_ascii=False)

            parsed_args: dict[str, Any] | None = None
            parse_error: str | None = None
            try:
                loaded = json.loads(raw_args_str or "{}")
                if isinstance(loaded, dict):
                    parsed_args = loaded
                else:
                    parse_error = f"Expected JSON object for arguments, got {type(loaded).__name__}"
            except json.JSONDecodeError as exc:
                parse_error = f"Invalid JSON arguments: {exc}"

            parsed_tool_calls.append(
                ToolCall(
                    id=tc.get("id") or f"call_{idx}",
                    name=fn.get("name") or "",
                    raw_arguments=raw_args_str,
                    parsed_arguments=parsed_args,
                    parse_error=parse_error,
                )
            )

        return LLMResponseRecord(
            response_id=data.get("id"),
            model=data.get("model") or self.model,
            content=content,
            reasoning_content=reasoning_content,
            finish_reason=choice.get("finish_reason"),
            latency_ms=latency_ms,
            retry_count=retry_count,
            usage=Usage.from_provider_dict(data.get("usage")),
            tool_calls=parsed_tool_calls,
        )
