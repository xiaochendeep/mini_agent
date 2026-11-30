from __future__ import annotations

import json
from pathlib import Path

from mini_agent import (
    Agent,
    ConsoleLoggerHook,
    JsonFileSessionStore,
    LLMResponseRecord,
    MockLLMProvider,
    ToolCall,
    Usage,
    tool,
)


@tool
def multiply(x: int, y: int) -> int:
    """Multiply two integers."""
    return x * y


@tool
def lookup_doc(topic: str) -> str:
    """Lookup local architecture note."""
    return f"[Doc:{topic}] Isolated short-term memory keeps parent context clean and cacheable."


def main() -> None:
    base_dir = Path(__file__).resolve().parent.parent

    def scripted_handler(messages, tools, params):
        is_child = any("delegated subtask" in m.content for m in messages if m.role == "system")
        tool_msgs = [m for m in messages if m.role == "tool"]

        if is_child:
            if not tool_msgs:
                user_text = messages[-1].content
                if "multiply" in user_text.lower() or "计算" in user_text:
                    args = {"x": 25, "y": 40}
                    tc_name = "multiply"
                else:
                    args = {"topic": "subagent"}
                    tc_name = "lookup_doc"
                return LLMResponseRecord(
                    model="mock-llm",
                    finish_reason="tool_calls",
                    usage=Usage.from_provider_dict({"prompt_tokens": 110, "completion_tokens": 22}),
                    tool_calls=[
                        ToolCall(
                            id="sub_call_1",
                            name=tc_name,
                            raw_arguments=json.dumps(args),
                            parsed_arguments=args,
                        )
                    ],
                )
            return LLMResponseRecord(
                model="mock-llm",
                content=f"Sub-agent result: {tool_msgs[-1].content}",
                finish_reason="stop",
                usage=Usage.from_provider_dict(
                    {
                        "prompt_tokens": 150,
                        "completion_tokens": 30,
                        "prompt_tokens_details": {"cached_tokens": 100},
                    }
                ),
            )

        # Main agent
        if not tool_msgs:
            sub1 = {"agent_name": "doc_worker", "task": "调研 subagent 隔离优势", "allowed_tools": ["lookup_doc"]}
            sub2 = {"agent_name": "math_worker", "task": "计算 25 * 40", "allowed_tools": ["multiply"]}
            return LLMResponseRecord(
                model="mock-llm",
                finish_reason="tool_calls",
                usage=Usage.from_provider_dict({"prompt_tokens": 220, "completion_tokens": 55}),
                tool_calls=[
                    ToolCall(id="call_sub_1", name="run_subagent", raw_arguments=json.dumps(sub1), parsed_arguments=sub1),
                    ToolCall(id="call_sub_2", name="run_subagent", raw_arguments=json.dumps(sub2), parsed_arguments=sub2),
                ],
            )

        return LLMResponseRecord(
            model="mock-llm",
            content="汇总结果：\n" + "\n".join(f"- {m.content}" for m in tool_msgs),
            finish_reason="stop",
            usage=Usage.from_provider_dict(
                {
                    "prompt_tokens": 340,
                    "completion_tokens": 42,
                    "prompt_tokens_details": {"cached_tokens": 200},
                }
            ),
        )

    agent = Agent(
        provider=MockLLMProvider(handler=scripted_handler),
        tools=[multiply, lookup_doc],
        session_store=JsonFileSessionStore(base_dir / "sessions"),
        session_id="demo_subagent",
        enable_subagent=True,
        max_depth=1,
        hooks=[ConsoleLoggerHook()],
    )

    res = agent.run_sync("并行调度子 Agent 完成文档调研与乘法计算")
    print("\nFinal Answer:\n", res.final_answer)
    print("\nSelf Usage:", res.run_record.self_usage.model_dump())
    print("Total Usage (with subagents):", res.run_record.total_usage.model_dump())


if __name__ == "__main__":
    main()
