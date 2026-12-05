"""Streaming Responses adapter, including durable reasoning/tool continuation."""
from __future__ import annotations

import json
import time
from typing import Any

import httpx

from .base import LLMParams, LLMProvider
from ..types import LLMResponseRecord, Message, ToolCall, Usage


class ResponsesProvider(LLMProvider):
    def __init__(self, model: str, base_url: str, api_key: str = "", *, transport=None,
                 max_output_tokens: int = 2048, reasoning_effort: str = "low"):
        self.model, self.base_url, self.api_key = model, base_url.rstrip("/"), api_key
        self.transport = transport
        self.max_output_tokens, self.reasoning_effort = max_output_tokens, reasoning_effort
        self.on_delta = None

    @staticmethod
    def wire_messages(messages: list[Message]) -> list[dict[str, Any]]:
        items = []
        for m in messages:
            if m.role == "assistant" and m.response_items:
                items.extend(m.response_items)
            elif m.role == "tool":
                items.append({"type": "function_call_output", "call_id": m.tool_call_id, "output": m.content})
            elif m.role == "assistant" and m.tool_calls:
                if m.content:
                    items.append({"role": "assistant", "content": m.content})
                items.extend({"type": "function_call", "call_id": c.id, "name": c.name,
                              "arguments": c.raw_arguments} for c in m.tool_calls)
            else:
                items.append({"role": "developer" if m.role == "system" else m.role, "content": m.content})
        return items

    async def generate(self, messages, tools=None, params: LLMParams | None = None):
        started = time.monotonic()
        payload = {"model": self.model, "input": self.wire_messages(messages), "stream": True,
                   "store": False, "include": ["reasoning.encrypted_content"],
                   "reasoning": {"effort": self.reasoning_effort},
                   "max_output_tokens": (params.max_tokens if params else None) or self.max_output_tokens}
        if tools:
            payload["tools"] = [{"type": "function", **t["function"], "strict": False} for t in tools]
            payload["tool_choice"] = "auto"
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        response = None
        async with httpx.AsyncClient(transport=self.transport, timeout=httpx.Timeout(180, connect=10)) as client:
            async with client.stream("POST", self.base_url + "/responses", json=payload, headers=headers) as stream:
                if stream.status_code >= 400:
                    await stream.aread()
                    stream.raise_for_status()
                if "text/event-stream" not in stream.headers.get("content-type", ""):
                    response = json.loads(await stream.aread())
                else:
                    data_lines = []
                    async for line in stream.aiter_lines():
                        if line.startswith("data:"):
                            data_lines.append(line[5:].strip())
                        elif not line and data_lines:
                            raw = "\n".join(data_lines)
                            data_lines = []
                            if raw == "[DONE]":
                                continue
                            event = json.loads(raw)
                            kind = event.get("type", "")
                            if kind in {"error", "response.failed"}:
                                raise RuntimeError("Model response failed: " + str(event.get("error", event.get("response", {}).get("error", "unknown"))))
                            if kind == "response.output_text.delta" and self.on_delta:
                                await self.on_delta(event.get("delta", ""))
                            if kind in {"response.completed", "response.incomplete"}:
                                response = event["response"]
        if response is None:
            raise RuntimeError("Responses stream ended without a terminal response")
        if response.get("status") == "incomplete":
            raise RuntimeError("Model output limit reached; response was not completed")
        output = response.get("output", [])
        content, reasoning, calls = [], [], []
        for item in output:
            if item.get("type") == "message":
                content.extend(p.get("text", "") for p in item.get("content", []) if p.get("type") == "output_text")
            elif item.get("type") == "reasoning":
                reasoning.extend(p.get("text", "") for p in item.get("summary", []))
            elif item.get("type") == "function_call":
                calls.append(ToolCall(id=item["call_id"], name=item["name"], raw_arguments=item.get("arguments", "{}")))
        u = response.get("usage") or {}
        usage = Usage(input_tokens=u.get("input_tokens", 0), output_tokens=u.get("output_tokens", 0),
                      total_tokens=u.get("total_tokens", 0),
                      uncached_input_tokens=max(0,u.get("input_tokens",0)-(u.get("input_tokens_details") or {}).get("cached_tokens",0)),
                      output_text_tokens=max(0,u.get("output_tokens",0)-(u.get("output_tokens_details") or {}).get("reasoning_tokens",0)),
                      cache_read_tokens=(u.get("input_tokens_details") or {}).get("cached_tokens", 0),
                      reasoning_tokens=(u.get("output_tokens_details") or {}).get("reasoning_tokens", 0), raw_usage=u)
        return LLMResponseRecord(model=response.get("model", self.model), content="".join(content),
                                 reasoning_content="".join(reasoning) or None, response_items=output,
                                 tool_calls=calls, usage=usage, finish_reason="tool_calls" if calls else "stop",
                                 latency_ms=(time.monotonic() - started) * 1000)
