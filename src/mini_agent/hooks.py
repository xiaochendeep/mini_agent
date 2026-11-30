from __future__ import annotations

from .types import (
    AgentContext,
    CompactionRecord,
    LLMResponseRecord,
    RunRecord,
    ToolCall,
    ToolExecutionRecord,
)


class AgentHook:
    """Async lifecycle hook protocol for observing main and sub-agent execution."""

    async def on_run_start(self, ctx: AgentContext, run_record: RunRecord) -> None:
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
