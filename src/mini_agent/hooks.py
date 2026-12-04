from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from .types import (
    AgentContext,
    CompactionRecord,
    LLMResponseRecord,
    RunRecord,
    ToolCall,
    ToolExecutionRecord,
    new_id,
    utc_now_iso,
)

if TYPE_CHECKING:
    from .tools.base import Tool


class AgentHook:
    """Async lifecycle hook protocol for observing main and sub-agent execution."""

    async def on_run_start(self, ctx: AgentContext, run_record: RunRecord) -> None:
        return None

    async def before_tool(
        self,
        ctx: AgentContext,
        run_id: str,
        step_index: int,
        tool_call: ToolCall,
        tool: Tool | None,
    ) -> str | None:
        """Gate a tool call before execution. Return a reason string to deny it, or None to allow."""
        return None

    async def on_step_start(self, ctx: AgentContext, run_id: str, step_index: int) -> None:
        return None

    async def on_llm_end(
        self,
        ctx: AgentContext,
        run_id: str,
        step_index: int,
        llm_response: LLMResponseRecord,
    ) -> None:
        return None

    async def on_tool_start(
        self,
        ctx: AgentContext,
        run_id: str,
        step_index: int,
        tool_call: ToolCall,
    ) -> None:
        return None

    async def on_tool_end(
        self,
        ctx: AgentContext,
        run_id: str,
        step_index: int,
        execution: ToolExecutionRecord,
    ) -> None:
        return None

    async def on_subagent_start(
        self,
        parent_ctx: AgentContext,
        child_ctx: AgentContext,
        task: str,
        tool_call_id: str,
    ) -> None:
        return None

    async def on_subagent_end(
        self,
        parent_ctx: AgentContext,
        child_ctx: AgentContext,
        child_run_record: RunRecord,
        tool_call_id: str,
    ) -> None:
        return None

    async def on_error(self, ctx: AgentContext, run_id: str, error: Exception) -> None:
        return None

    async def on_compaction(
        self,
        ctx: AgentContext,
        run_id: str,
        record: CompactionRecord,
    ) -> None:
        return None

    async def on_suggestions(
        self,
        ctx: AgentContext,
        run_id: str,
        suggestions: list[str],
    ) -> None:
        return None

    async def on_run_end(self, ctx: AgentContext, run_record: RunRecord) -> None:
        return None


class ConsoleLoggerHook(AgentHook):
    """Indented console logger showing steps, tools, sub-agent nesting, and cache/token metrics."""

    def _prefix(self, ctx: AgentContext) -> str:
        indent = "  " * ctx.depth
        return f"{indent}[{ctx.role}:{ctx.agent_name}|d={ctx.depth}]"

    async def on_run_start(self, ctx: AgentContext, run_record: RunRecord) -> None:
        print(f"{self._prefix(ctx)} Run {run_record.run_id} started")

    async def on_step_start(self, ctx: AgentContext, run_id: str, step_index: int) -> None:
        print(f"{self._prefix(ctx)} Step {step_index} -> calling LLM")

    async def on_llm_end(
        self,
        ctx: AgentContext,
        run_id: str,
        step_index: int,
        llm_response: LLMResponseRecord,
    ) -> None:
        u = llm_response.usage
        print(
            f"{self._prefix(ctx)} Step {step_index} LLM done ({llm_response.latency_ms}ms) "
            f"in={u.input_tokens}(cache_hit={u.cache_read_tokens}) "
            f"out={u.output_tokens}(reasoning={u.reasoning_tokens}) "
            f"tools={len(llm_response.tool_calls)}"
        )

    async def on_tool_start(
        self,
        ctx: AgentContext,
        run_id: str,
        step_index: int,
        tool_call: ToolCall,
    ) -> None:
        print(f"{self._prefix(ctx)}   Tool -> {tool_call.name}({tool_call.raw_arguments})")

    async def on_tool_end(
        self,
        ctx: AgentContext,
        run_id: str,
        step_index: int,
        execution: ToolExecutionRecord,
    ) -> None:
        status = "ERR" if execution.is_error else "OK"
        print(
            f"{self._prefix(ctx)}   Tool <- {execution.tool_name} [{status}] "
            f"({execution.duration_ms}ms, {execution.output_chars} chars)"
        )

    async def on_subagent_start(
        self,
        parent_ctx: AgentContext,
        child_ctx: AgentContext,
        task: str,
        tool_call_id: str,
    ) -> None:
        preview = task if len(task) <= 80 else task[:77] + "..."
        print(f"{self._prefix(parent_ctx)}   Spawning subagent '{child_ctx.agent_name}': {preview}")

    async def on_subagent_end(
        self,
        parent_ctx: AgentContext,
        child_ctx: AgentContext,
        child_run_record: RunRecord,
        tool_call_id: str,
    ) -> None:
        print(
            f"{self._prefix(parent_ctx)}   Subagent '{child_ctx.agent_name}' finished "
            f"[{child_run_record.status}] steps={child_run_record.total_steps} "
            f"tokens={child_run_record.total_usage.total_tokens}"
        )

    async def on_error(self, ctx: AgentContext, run_id: str, error: Exception) -> None:
        print(f"{self._prefix(ctx)} ERROR in {run_id}: {type(error).__name__}: {error}")

    async def on_run_end(self, ctx: AgentContext, run_record: RunRecord) -> None:
        u = run_record.total_usage
        print(
            f"{self._prefix(ctx)} Run {run_record.run_id} {run_record.status} "
            f"({run_record.duration_ms}ms) self_steps={run_record.self_steps} "
            f"total_steps={run_record.total_steps} total_tokens={u.total_tokens}"
        )


ApprovalMode = Literal["ask", "auto", "deny"]


class ApprovalRequest(BaseModel):
    approval_id: str = Field(default_factory=lambda: new_id("appr"))
    session_id: str | None = None
    task_id: str | None = None
    run_id: str = ""
    agent_name: str = ""
    depth: int = 0
    tool_call_id: str
    tool_name: str
    risk: str
    arguments: dict[str, Any] | None = None
    raw_arguments: str = ""
    created_at: str = Field(default_factory=utc_now_iso)


class ApprovalBroker:
    """Holds pending human approvals; `resolve` is called from the API layer."""

    def __init__(self, audit=None) -> None:
        self._pending: dict[str, tuple[ApprovalRequest, asyncio.Future[tuple[bool, str]]]] = {}
        self.audit = audit

    def pending(self) -> list[ApprovalRequest]:
        return [req for req, _ in self._pending.values()]

    async def request(self, req: ApprovalRequest, timeout: float) -> tuple[bool, str]:
        fut: asyncio.Future[tuple[bool, str]] = asyncio.get_running_loop().create_future()
        self._pending[req.approval_id] = (req, fut)
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError:
            return False, f"approval timed out after {timeout:.0f}s"
        finally:
            self._pending.pop(req.approval_id, None)
            if self.audit:
                self.audit(req, "approval_closed", {})

    def resolve(self, approval_id: str, approved: bool, reason: str = "") -> bool:
        entry = self._pending.get(approval_id)
        if entry is None:
            return False
        req, fut = entry
        if not fut.done():
            self._pending.pop(approval_id, None)
            if self.audit:
                self.audit(req, "approval_decision", {"approved": approved, "reason": reason})
            fut.get_loop().call_soon_threadsafe(_set_future_result, fut, (approved, reason))
            return True
        return False


def _set_future_result(fut: asyncio.Future[tuple[bool, str]], value: tuple[bool, str]) -> None:
    if not fut.done():
        fut.set_result(value)


class ApprovalHook(AgentHook):
    """Requires approval for tools at or above `min_risk` (see `Tool.risk`).

    mode="auto" allows everything, "deny" rejects risky calls outright, and "ask"
    publishes an `ApprovalRequest` through `notify` and waits for the broker.
    """

    def __init__(
        self,
        broker: ApprovalBroker | None = None,
        mode: ApprovalMode = "ask",
        min_risk: Literal["write", "destructive"] = "write",
        timeout: float = 120.0,
        notify: Callable[[ApprovalRequest], Awaitable[None]] | None = None,
        session_id: str | None = None,
        task_id: str | None = None,
    ) -> None:
        self.broker = broker or ApprovalBroker()
        self.mode = mode
        self.min_risk = min_risk
        self.timeout = timeout
        self.notify = notify
        self.session_id = session_id
        self.task_id = task_id

    async def before_tool(
        self,
        ctx: AgentContext,
        run_id: str,
        step_index: int,
        tool_call: ToolCall,
        tool: Tool | None,
    ) -> str | None:
        from .tools.base import risk_at_least

        if tool is None or tool.is_subagent_tool or self.mode == "auto":
            return None
        if not risk_at_least(tool.risk, self.min_risk):
            return None
        if self.mode == "deny":
            return f"tool '{tool.name}' (risk={tool.risk}) is blocked by approval policy"

        req = ApprovalRequest(
            session_id=self.session_id,
            task_id=self.task_id,
            run_id=run_id,
            agent_name=ctx.agent_name,
            depth=ctx.depth,
            tool_call_id=tool_call.id,
            tool_name=tool.name,
            risk=tool.risk,
            arguments=tool_call.parsed_arguments,
            raw_arguments=tool_call.raw_arguments,
        )
        waiter = asyncio.ensure_future(self.broker.request(req, timeout=self.timeout))
        try:
            await asyncio.sleep(0)
            if self.notify is not None:
                await self.notify(req)
            approved, reason = await waiter
        finally:
            if not waiter.done():
                waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)
        if approved:
            return None
        return f"user rejected tool '{tool.name}'" + (f": {reason}" if reason else "")
