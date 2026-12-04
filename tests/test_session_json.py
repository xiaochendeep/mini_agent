from __future__ import annotations

import json

import pytest

from mini_agent import (
    Agent,
    JsonFileSessionStore,
    LLMResponseRecord,
    MemoryManager,
    MockLLMProvider,
    ShortTermMemory,
    ToolCall,
    Usage,
    tool,
)


@tool(risk="read")
def double(n: int) -> int:
    """Double a number."""
    return n * 2


@pytest.mark.asyncio
async def test_per_step_atomic_json_and_multi_turn_resume(tmp_path):
    store = JsonFileSessionStore(tmp_path / "sessions")

    # Turn 1: tool call + final answer
    p1 = MockLLMProvider(
        responses=[
            LLMResponseRecord(
                model="mock-a",
                finish_reason="tool_calls",
                usage=Usage.from_provider_dict({"prompt_tokens": 100, "completion_tokens": 20}),
                tool_calls=[
                    ToolCall(id="c1", name="double", raw_arguments='{"n": 21}', parsed_arguments={"n": 21})
                ],
            ),
            LLMResponseRecord(
                model="mock-a",
                content="Result is 42.",
                finish_reason="stop",
                usage=Usage.from_provider_dict(
                    {
                        "prompt_tokens": 150,
                        "completion_tokens": 15,
                        "prompt_tokens_details": {"cached_tokens": 100},
                    }
                ),
            ),
        ]
    )

    agent1 = Agent(
        provider=p1,
        tools=[double],
        memory=MemoryManager(short_term=ShortTermMemory(high_watermark_messages=10, low_watermark_messages=6)),
        session_store=store,
        session_id="sess_resume_test",
        enable_subagent=False,
    )
    r1 = await agent1.run("double 21")
    assert r1.status == "completed"
    assert r1.final_answer == "Result is 42."

    json_file = tmp_path / "sessions" / "sess_resume_test.json"
    assert json_file.exists()
    raw = json.loads(json_file.read_text(encoding="utf-8"))
    assert raw["summary"]["total_runs"] == 1
    assert raw["summary"]["self_steps"] == 2
    assert raw["summary"]["self_usage"]["cache_read_tokens"] == 100
    assert raw["runs"][0]["steps"][0]["tool_executions"][0]["output"] == "42"

    # Turn 2: reload by session_id into a fresh Agent instance and fail mid-run -> step 1 still persisted!
    p2 = MockLLMProvider(
        responses=[
            LLMResponseRecord(
                model="mock-a",
                finish_reason="tool_calls",
                usage=Usage.from_provider_dict({"prompt_tokens": 200, "completion_tokens": 25}),
                tool_calls=[
                    ToolCall(id="c2", name="double", raw_arguments='{"n": 5}', parsed_arguments={"n": 5})
                ],
            ),
            # 2nd response missing -> raises RuntimeError mid-run
        ]
    )
    agent2 = Agent(
        provider=p2,
        tools=[double],
        session_store=store,
        session_id="sess_resume_test",
        enable_subagent=False,
    )
    r2 = await agent2.run("double 5 then fail")
    assert r2.status == "error"
    assert len(p2.call_history[0]["messages"]) > 2  # Turn 1 history was restored!

    reloaded = store.load("sess_resume_test")
    assert reloaded is not None
    assert len(reloaded.runs) == 2
    assert reloaded.runs[1].status == "error"
    assert len(reloaded.runs[1].steps) == 1  # Step 1 persisted before Step 2 crash!
