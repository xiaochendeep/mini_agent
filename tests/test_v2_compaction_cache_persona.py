from __future__ import annotations

import json

import httpx
import pytest

from mini_agent import (
    Agent,
    JsonFileSessionStore,
    LLMResponseRecord,
    MemoryManager,
    Message,
    MockLLMProvider,
    OpenAICompatibleProvider,
    PersonalizationConfig,
    ShortTermMemory,
    ToolCall,
    Usage,
    compile_persona_prompt,
    resolve_model_profile,
)


def test_model_profile_and_persona_compilation():
    claude = resolve_model_profile("claude-3-7-sonnet")
    assert claude.context_window == 200_000
    assert claude.cache_strategy == "explicit_breakpoints"

    ds = resolve_model_profile("deepseek-chat")
    assert ds.context_window == 64_000
    assert ds.cache_strategy == "implicit_prefix"

    overridden = resolve_model_profile("deepseek-chat", custom_context_window=128_000)
    assert overridden.context_window == 128_000

    persona = PersonalizationConfig(
        base_style="concise",
        warmth="more",
        emoji="none",
        visual_answers="more_visual",
        headers_and_lists="structured",
        custom_instructions="Always cite file paths.",
    )
    compiled = compile_persona_prompt("Base prompt.", persona)
    assert "Base prompt." in compiled
    assert "[Response Style & Personalization]" in compiled
    assert "Do not use any emojis" in compiled
    assert "Always cite file paths." in compiled


@pytest.mark.asyncio
async def test_explicit_cache_breakpoints_for_claude():
    captured_payload: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_payload
        captured_payload = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "model": "claude-3-7-sonnet",
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
                "usage": {
                    "input_tokens": 100,
                    "cache_read_input_tokens": 80,
                    "cache_creation_input_tokens": 20,
                    "output_tokens": 10,
                },
            },
        )

    provider = OpenAICompatibleProvider(
        model="claude-3-7-sonnet",
        api_key="k",
        base_url="https://api.example.com/v1",
        transport=httpx.MockTransport(handler),
    )
    resp = await provider.generate(
        [
            Message(role="system", content="You are helpful."),
            Message(role="user", content="turn 1"),
            Message(role="assistant", content="ans 1"),
            Message(role="user", content="turn 2"),
        ]
    )
    assert resp.usage.cache_read_tokens == 80
    assert resp.usage.cache_write_tokens == 20
    # System message and penultimate stable message get cache_control breakpoints
    assert captured_payload["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert captured_payload["messages"][-2]["content"][0]["cache_control"] == {"type": "ephemeral"}


@pytest.mark.asyncio
async def test_auto_compaction_at_80_percent_and_suggestions(tmp_path):
    store = JsonFileSessionStore(tmp_path / "sessions")

    def handler(messages, tools, params):
        if messages and messages[0].role == "system" and "<context_summary>" in messages[0].content:
            return LLMResponseRecord(
                model="mock-compact",
                content="Summary: user asked earlier about alpha and beta.",
                finish_reason="stop",
                usage=Usage(input_tokens=80, output_tokens=15, total_tokens=95),
            )
        return LLMResponseRecord(
            model="mock-compact",
            content="Here is your latest answer.",
            finish_reason="stop",
            usage=Usage(input_tokens=450, output_tokens=20, total_tokens=470),
        )

    provider = MockLLMProvider(handler=handler, model="mock-compact")
    stm = ShortTermMemory(high_watermark_messages=100, low_watermark_messages=60)
    # Seed 4 turns of history (~8 messages) + atomic tool block
    stm.extend(
        [
            Message(role="user", content="A" * 200),
            Message(role="assistant", content="", tool_calls=[ToolCall(id="t1", name="fn", raw_arguments="{}")]),
            Message(role="tool", tool_call_id="t1", name="fn", content="B" * 200),
            Message(role="assistant", content="C" * 200),
            Message(role="user", content="D" * 200),
            Message(role="assistant", content="E" * 200),
        ]
    )

    agent = Agent(
        provider=provider,
        memory=MemoryManager(short_term=stm),
        session_store=store,
        session_id="sess_compact",
        auto_compact=True,
        compact_threshold_ratio=0.80,
        context_window=400,  # 80% = 320 tokens; seeded history exceeds 320 -> triggers compaction!
        enable_subagent=False,
        enable_suggestions=True,
    )

    res = await agent.run("Final question")
    assert res.status == "completed"
    assert len(res.session_record.compactions) == 1
    cmp_rec = res.session_record.compactions[0]
    assert cmp_rec.mode == "summarize"
    assert "<context_summary>" in cmp_rec.summary_text
    assert cmp_rec.summarized_message_count >= 1
    # Full raw history preserved in JSON!
    assert len(res.session_record.messages) == 8
    # Follow-up suggestions generated
    assert len(res.run_record.suggestions) >= 2
