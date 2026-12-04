from __future__ import annotations

import asyncio
import json

from mini_agent import (
    Agent,
    AgentProfile,
    ApprovalBroker,
    ApprovalHook,
    LLMResponseRecord,
    MockLLMProvider,
    ToolCall,
    tool,
)

writes: list[str] = []


@tool(risk="write")
async def write_note(text: str) -> str:
    """Persist a note."""
    writes.append(text)
    return "saved"


@tool(risk="read")
def read_note() -> str:
    """Read notes."""
    return "notes"


@tool(name="grafana__query_prometheus", risk="read")
def query_prometheus(expr: str) -> str:
    """Query metrics."""
    return f"value({expr})=1"


@tool(name="grafana__update_dashboard", risk="write")
def update_dashboard(uid: str) -> str:
    """Modify a dashboard."""
    return "updated"


def _call(name: str, args: dict, call_id: str = "c1") -> LLMResponseRecord:
    return LLMResponseRecord(
        model="mock",
        finish_reason="tool_calls",
        tool_calls=[ToolCall(id=call_id, name=name, raw_arguments=json.dumps(args), parsed_arguments=args)],
    )


def _final(text: str = "done") -> LLMResponseRecord:
    return LLMResponseRecord(model="mock", content=text, finish_reason="stop")


def _agent(responses, hook, tools=None, **kw):
    return Agent(
        provider=MockLLMProvider(responses=responses),
        tools=tools or [write_note, read_note],
        enable_subagent=False,
        enable_memory_tools=False,
        hooks=[hook],
        **kw,
    )


async def test_deny_mode_blocks_risky_tools_but_not_reads():
    writes.clear()
    hook = ApprovalHook(mode="deny")
    agent = _agent([_call("write_note", {"text": "x"}), _call("read_note", {}, "c2"), _final()], hook)
    result = await agent.run("go")
    first, second = (s.tool_executions[0] for s in result.run_record.steps[:2])
    assert first.is_error and first.error_type == "ToolDenied"
    assert not second.is_error and second.output == "notes"
    assert writes == []


async def test_ask_mode_waits_for_broker_decision():
    writes.clear()
    broker = ApprovalBroker()
    seen = []

    async def notify(req):
        seen.append(req)
        asyncio.get_running_loop().call_later(0.01, broker.resolve, req.approval_id, True)

    hook = ApprovalHook(broker=broker, mode="ask", notify=notify, session_id="s1")
    result = await _agent([_call("write_note", {"text": "approved"}), _final()], hook).run("go")
    assert writes == ["approved"]
    assert seen[0].tool_name == "write_note" and seen[0].risk == "write" and seen[0].session_id == "s1"
    assert result.run_record.steps[0].tool_executions[0].output == "saved"
    assert broker.pending() == []


async def test_ask_mode_rejection_and_timeout():
    writes.clear()
    broker = ApprovalBroker()

    async def reject(req):
        asyncio.get_running_loop().call_later(0.01, broker.resolve, req.approval_id, False, "not now")

    hook = ApprovalHook(broker=broker, mode="ask", notify=reject)
    result = await _agent([_call("write_note", {"text": "x"}), _final()], hook).run("go")
    ex = result.run_record.steps[0].tool_executions[0]
    assert ex.error_type == "ToolDenied" and "not now" in ex.output

    timeout_hook = ApprovalHook(mode="ask", timeout=0.05)
    result = await _agent([_call("write_note", {"text": "x"}), _final()], timeout_hook).run("go")
    assert "timed out" in result.run_record.steps[0].tool_executions[0].output
    assert writes == []


async def test_min_risk_destructive_lets_write_tools_through():
    writes.clear()
    hook = ApprovalHook(mode="deny", min_risk="destructive")
    await _agent([_call("write_note", {"text": "ok"}), _final()], hook).run("go")
    assert writes == ["ok"]


async def test_subagent_profile_scopes_tools_and_prompt():
    sre = AgentProfile(
        name="sre_agent",
        description="SRE",
        system_prompt="You are SRE.",
        allowed_tools=["grafana__*"],
        read_only=True,
        max_steps=3,
    )
    seen_sub_tools: list[set[str]] = []

    def handler(messages, tools, params):
        names = {(t.get("function") or {}).get("name") for t in (tools or [])}
        system = next(m.content for m in messages if m.role == "system")
        tool_msgs = [m for m in messages if m.role == "tool"]
        if system.startswith("You are SRE."):
            seen_sub_tools.append(names)
            if not tool_msgs:
                return _call("grafana__query_prometheus", {"expr": "up"}, "sub1")
            return _final(f"sub saw {tool_msgs[-1].content}")
        assert "sre_agent" in next(t for t in tools if t["function"]["name"] == "run_subagent")["function"]["description"]
        if not tool_msgs:
            return _call("run_subagent", {"task": "check uptime", "profile": "sre_agent"}, "main1")
        if len(tool_msgs) == 1:
            return _call("run_subagent", {"task": "x", "profile": "nope"}, "main2")
        return _final("main done")

    agent = Agent(
        provider=MockLLMProvider(handler=handler),
        tools=[write_note, read_note, query_prometheus, update_dashboard],
        enable_memory_tools=False,
        agent_profiles=[sre],
    )
    result = await agent.run("investigate")
    assert seen_sub_tools[0] == {"grafana__query_prometheus"}
    sub_ex = result.run_record.steps[0].tool_executions[0]
    assert sub_ex.output == "sub saw value(up)=1"
    assert sub_ex.subagent_trace.agent_name.startswith("sre_agent_")
    unknown = result.run_record.steps[1].tool_executions[0]
    assert unknown.error_type == "UnknownProfile"
