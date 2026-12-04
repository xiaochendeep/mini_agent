from __future__ import annotations

import json

import pytest

from mini_agent import (
    Agent,
    JsonFileSessionStore,
    JsonLongTermMemory,
    LLMResponseRecord,
    MemoryManager,
    MockLLMProvider,
    ToolCall,
    Usage,
    tool,
)


@tool(risk="read")
def secret_tool(x: str) -> str:
    """A tool only granted selectively."""
    return f"secret:{x}"


@tool(risk="read")
def add(a: int, b: int) -> int:
    """Add integers."""
    return a + b


@pytest.mark.asyncio
async def test_isomorphic_concurrent_subagents_and_isolation(tmp_path):
    store = JsonFileSessionStore(tmp_path / "sessions")
    ltm = JsonLongTermMemory(tmp_path / "memory", namespace="iso")
    ltm.add("Company policy: always cite sources.", category="policy", importance=5)

    def handler(messages, tools, params):
        tool_names = {(t.get("function") or {}).get("name") for t in (tools or [])}
        is_sub = any("delegated subtask" in m.content for m in messages if m.role == "system")
        tool_msgs = [m for m in messages if m.role == "tool"]

        if is_sub:
            # Verify subagent cannot see run_subagent when max_depth=1
            assert "run_subagent" not in tool_names
            # Verify subagent long-term memory is readonly -> save_memory excluded
            assert "save_memory" not in tool_names
            if not tool_msgs:
                if "add" in tool_names:
                    args = {"a": 7, "b": 8}
                    return LLMResponseRecord(
                        model="mock-sub",
                        finish_reason="tool_calls",
                        usage=Usage.from_provider_dict({"prompt_tokens": 50, "completion_tokens": 10}),
                        tool_calls=[ToolCall(id="sub_add", name="add", raw_arguments=json.dumps(args), parsed_arguments=args)],
                    )
                return LLMResponseRecord(
                    model="mock-sub",
                    content="No tool needed",
                    finish_reason="stop",
                    usage=Usage.from_provider_dict({"prompt_tokens": 40, "completion_tokens": 10}),
                )
            return LLMResponseRecord(
                model="mock-sub",
                content=f"sum={tool_msgs[-1].content}",
                finish_reason="stop",
                usage=Usage.from_provider_dict({"prompt_tokens": 70, "completion_tokens": 15}),
            )

        # Main agent
        if not tool_msgs:
            assert "run_subagent" in tool_names
            s1 = {"agent_name": "worker_a", "task": "compute 7+8", "allowed_tools": ["add", "secret_tool"]}
            s2 = {"agent_name": "worker_b", "task": "summarize policy", "allowed_tools": []}
            return LLMResponseRecord(
                model="mock-main",
                finish_reason="tool_calls",
                usage=Usage.from_provider_dict({"prompt_tokens": 120, "completion_tokens": 30}),
                tool_calls=[
                    ToolCall(id="mc1", name="run_subagent", raw_arguments=json.dumps(s1), parsed_arguments=s1),
                    ToolCall(id="mc2", name="run_subagent", raw_arguments=json.dumps(s2), parsed_arguments=s2),
                ],
            )
        return LLMResponseRecord(
            model="mock-main",
            content=" | ".join(m.content for m in tool_msgs),
            finish_reason="stop",
            usage=Usage.from_provider_dict({"prompt_tokens": 200, "completion_tokens": 25}),
        )

    agent = Agent(
        provider=MockLLMProvider(handler=handler),
        tools=[add, secret_tool],
        memory=MemoryManager(long_term=ltm),
        session_store=store,
        session_id="sess_sub",
        max_depth=1,
        subagent_long_term_mode="readonly",
    )

    res = await agent.run("run two workers")
    assert res.status == "completed"
    assert "sum=15" in res.final_answer
    assert "No tool needed" in res.final_answer

    run = res.run_record
    # Main took 2 steps; worker_a took 2 steps; worker_b took 1 step -> total_steps = 5
    assert run.self_steps == 2
    assert run.total_steps == 5
    assert run.self_usage.total_tokens == (150 + 225)
    assert run.total_usage.total_tokens == (150 + 225) + (60 + 85) + 50

    # Check nested subagent_trace in JSON
    execs = run.steps[0].tool_executions
    assert execs[0].subagent_trace is not None
    assert execs[0].subagent_trace.role == "subagent"
    assert execs[0].subagent_trace.depth == 1
    assert execs[0].subagent_trace.parent.tool_call_id == "mc1"

    # Context isolation: main short-term memory does NOT contain child's internal `add` tool call
    main_tool_names = [m.name for m in res.session_record.messages if m.role == "tool"]
    assert main_tool_names == ["run_subagent", "run_subagent"]


@pytest.mark.asyncio
async def test_nested_subagent_max_depth_2():
    def handler(messages, tools, params):
        tool_names = {(t.get("function") or {}).get("name") for t in (tools or [])}
        tool_msgs = [m for m in messages if m.role == "tool"]
        user_content = next((m.content for m in reversed(messages) if m.role == "user"), "")

        if "level2" in user_content:
            assert "run_subagent" not in tool_names
            return LLMResponseRecord(model="m", content="leaf_done", finish_reason="stop", usage=Usage(total_tokens=10))

        if "level1" in user_content:
            assert "run_subagent" in tool_names
            if not tool_msgs:
                args = {"agent_name": "leaf", "task": "level2 work"}
                return LLMResponseRecord(
                    model="m",
                    finish_reason="tool_calls",
                    usage=Usage(total_tokens=20),
                    tool_calls=[ToolCall(id="l1", name="run_subagent", raw_arguments=json.dumps(args), parsed_arguments=args)],
                )
            return LLMResponseRecord(model="m", content=f"l1:{tool_msgs[0].content}", finish_reason="stop", usage=Usage(total_tokens=20))

        # depth 0
        if not tool_msgs:
            args = {"agent_name": "mid", "task": "level1 work"}
            return LLMResponseRecord(
                model="m",
                finish_reason="tool_calls",
                usage=Usage(total_tokens=30),
                tool_calls=[ToolCall(id="l0", name="run_subagent", raw_arguments=json.dumps(args), parsed_arguments=args)],
            )
        return LLMResponseRecord(model="m", content=f"root:{tool_msgs[0].content}", finish_reason="stop", usage=Usage(total_tokens=30))

    agent = Agent(provider=MockLLMProvider(handler=handler), max_depth=2)
    res = await agent.run("start")
    assert res.final_answer == "root:l1:leaf_done"
    assert res.run_record.self_steps == 2
    assert res.run_record.total_steps == 5
    child = res.run_record.steps[0].tool_executions[0].subagent_trace
    assert child is not None and child.depth == 1
    grandchild = child.steps[0].tool_executions[0].subagent_trace
    assert grandchild is not None and grandchild.depth == 2
