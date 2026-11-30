from __future__ import annotations

import json
import os
from pathlib import Path

from mini_agent import (
    Agent,
    ConsoleLoggerHook,
    JsonFileSessionStore,
    JsonLongTermMemory,
    LLMResponseRecord,
    MemoryManager,
    MockLLMProvider,
    OpenAICompatibleProvider,
    ShortTermMemory,
    ToolCall,
    Usage,
    tool,
)


@tool
def add(a: int, b: int) -> int:
    """计算两个整数之和。"""
    return a + b


def build_provider():
    api_key = os.environ.get("MINI_AGENT_API_KEY", "").strip()
    if api_key:
        return OpenAICompatibleProvider(
            model=os.environ.get("MINI_AGENT_MODEL", "gpt-4o-mini"),
            api_key=api_key,
            base_url=os.environ.get("MINI_AGENT_BASE_URL", "https://api.openai.com/v1"),
        )
    # Offline mock fallback
    return MockLLMProvider(
        responses=[
            LLMResponseRecord(
                model="mock-llm",
                reasoning_content="Need to compute 1234 + 5678 using the add tool.",
                finish_reason="tool_calls",
                usage=Usage.from_provider_dict(
                    {
                        "prompt_tokens": 180,
                        "completion_tokens": 36,
                        "total_tokens": 216,
                        "prompt_tokens_details": {"cached_tokens": 0},
                        "completion_tokens_details": {"reasoning_tokens": 12},
                    }
                ),
                tool_calls=[
                    ToolCall(
                        id="call_add_1",
                        name="add",
                        raw_arguments=json.dumps({"a": 1234, "b": 5678}),
                        parsed_arguments={"a": 1234, "b": 5678},
                    )
                ],
            ),
            LLMResponseRecord(
                model="mock-llm",
                content="1234 + 5678 等于 **6912**。",
                finish_reason="stop",
                usage=Usage.from_provider_dict(
                    {
                        "prompt_tokens": 240,
                        "completion_tokens": 24,
                        "total_tokens": 264,
                        "prompt_tokens_details": {"cached_tokens": 180},
                    }
                ),
            ),
        ]
    )


def main() -> None:
    base_dir = Path(__file__).resolve().parent.parent
    session_store = JsonFileSessionStore(base_dir / "sessions")
    long_term = JsonLongTermMemory(base_dir / "memory", namespace="quickstart")

    agent = Agent(
        provider=build_provider(),
        system_prompt="你是一个简洁高效的中文助手。",
        tools=[add],
        memory=MemoryManager(
            short_term=ShortTermMemory(high_watermark_messages=40, low_watermark_messages=24),
            long_term=long_term,
        ),
        session_store=session_store,
        session_id="demo_quickstart",
        max_steps=6,
        hooks=[ConsoleLoggerHook()],
    )

    result = agent.run_sync("帮我算一下 1234 + 5678 等于多少？")
    print("\nFinal Answer:", result.final_answer)
    print("Total Usage:", result.run_record.total_usage.model_dump())
    print("Saved JSON:", (base_dir / "sessions" / f"{result.session_id}.json"))


if __name__ == "__main__":
    main()
