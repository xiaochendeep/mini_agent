from __future__ import annotations

import json

import httpx
import pytest

from mini_agent import Message, OpenAICompatibleProvider, Usage


def test_usage_normalization_openai_and_deepseek():
    openai_raw = {
        "prompt_tokens": 1200,
        "completion_tokens": 350,
        "total_tokens": 1550,
        "prompt_tokens_details": {"cached_tokens": 900, "cache_write_tokens": 100},
        "completion_tokens_details": {"reasoning_tokens": 120},
    }
    u1 = Usage.from_provider_dict(openai_raw)
    assert u1.input_tokens == 1200
    assert u1.cache_read_tokens == 900
    assert u1.cache_write_tokens == 100
    assert u1.uncached_input_tokens == 200
    assert u1.output_tokens == 350
    assert u1.reasoning_tokens == 120
    assert u1.output_text_tokens == 230
    assert u1.total_tokens == 1550
    assert u1.raw_usage == openai_raw

    deepseek_raw = {
        "prompt_tokens": 500,
        "completion_tokens": 80,
        "total_tokens": 580,
        "prompt_cache_hit_tokens": 320,
        "prompt_cache_miss_tokens": 180,
    }
    u2 = Usage.from_provider_dict(deepseek_raw)
    assert u2.cache_read_tokens == 320
    assert u2.uncached_input_tokens == 180

    combined = u1 + u2
    assert combined.input_tokens == 1700
    assert combined.cache_read_tokens == 1220
    assert combined.total_tokens == 2130
    assert combined.raw_usage is None


@pytest.mark.asyncio
async def test_openai_compat_retry_and_malformed_tool_args():
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, json={"error": "rate_limited"})
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl_123",
                "model": "deepseek-chat",
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "reasoning_content": "thinking...",
                            "tool_calls": [
                                {
                                    "id": "call_bad",
                                    "type": "function",
                                    "function": {
                                        "name": "add",
                                        "arguments": "{bad json",
                                    },
                                }
                            ],
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 40,
                    "total_tokens": 140,
                    "prompt_tokens_details": {"cached_tokens": 60},
                },
            },
        )

    transport = httpx.MockTransport(handler)
    provider = OpenAICompatibleProvider(
        model="deepseek-chat",
        api_key="test-key",
        base_url="https://api.example.com/v1",
        max_retries=2,
        retry_base_delay=0.01,
        transport=transport,
    )

    resp = await provider.generate([Message(role="user", content="hi")])
    assert attempts == 2
    assert resp.retry_count == 1
    assert resp.response_id == "chatcmpl_123"
    assert resp.reasoning_content == "thinking..."
    assert resp.usage.cache_read_tokens == 60
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].parse_error is not None
    assert resp.tool_calls[0].parsed_arguments is None
