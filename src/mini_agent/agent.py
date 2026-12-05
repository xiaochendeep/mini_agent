from __future__ import annotations

import asyncio
import contextlib
import json
import time
from typing import Any, Literal

from pydantic import ValidationError

from .hooks import AgentHook
from .llm.base import LLMParams, LLMProvider
from .memory.manager import MemoryManager
from .memory.short_term import ShortTermMemory, estimate_messages_tokens
from .memory.working import WorkingMemory
from .models_catalog import CacheStrategy, resolve_model_profile
from .personalization import PersonalizationConfig, compile_persona_prompt
from .session.store import SessionStore
from .tools.base import Tool
from .tools.memory_tools import create_memory_tools
from .tools.registry import ToolRegistry
from .tools.subagent_tool import AgentProfile, RunSubagentArgs, create_subagent_tool
from .types import (
    AgentContext,
    AgentResult,
    LLMRequestRecord,
    LLMResponseRecord,
    Message,
    ParentRef,
    RunRecord,
    SessionRecord,
    SessionSummary,
    StepRecord,
    ToolCall,
    ToolExecutionRecord,
    Usage,
    new_id,
    utc_now_iso,
)

DEFAULT_SYSTEM_PROMPT = "You are a helpful, accurate, and concise AI assistant."
DEFAULT_SUBAGENT_SYSTEM_PROMPT = (
    "You are an autonomous focused sub-agent executing a delegated subtask. "
    "Use the provided context and available tools carefully, and return a clear, "
    "fact-based final answer summarizing your findings and results."
)


class Agent:
    """Isomorphic Agent supporting main and sub-agent execution, 3-tier memory, and JSON tracing."""

    def __init__(
        self,
        provider: LLMProvider,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        tools: list[Tool] | None = None,
        memory: MemoryManager | None = None,
        session_store: SessionStore | None = None,
        session_id: str | None = None,
        agent_name: str = "main",
        context: AgentContext | None = None,
        max_steps: int = 10,
        enable_subagent: bool = True,
        max_depth: int = 1,
        subagent_max_steps: int | None = None,
        subagent_provider: LLMProvider | None = None,
        subagent_long_term_mode: Literal["readonly", "readwrite", "none"] = "readonly",
        save_subagent_sessions: bool = False,
        enable_memory_tools: bool = True,
        memory_tools_read_only: bool = False,
        record_input_messages: bool = False,
        raise_on_error: bool = False,
        auto_compact: bool = True,
        compact_threshold_ratio: float = 0.80,
        compact_mode: Literal["summarize", "watermark_trim"] = "summarize",
        context_window: int | None = None,
        cache_strategy: CacheStrategy | None = None,
        capacity_source: str = "catalog_fallback",
        personalization: PersonalizationConfig | None = None,
        enable_suggestions: bool = False,
        hooks: list[AgentHook] | None = None,
        agent_profiles: list[AgentProfile] | None = None,
        tool_write_lock: asyncio.Lock | None = None,
        tool_slots: asyncio.Semaphore | None = None,
    ) -> None:
        self.provider = provider
        self._tool_write_lock = tool_write_lock or asyncio.Lock()
        self._tool_slots = tool_slots or asyncio.Semaphore(8)
        self.system_prompt = system_prompt
        self.personalization = personalization
        self.effective_system_prompt = compile_persona_prompt(system_prompt, personalization)
        self.memory = memory or MemoryManager()
        self.session_store = session_store
        self.context = context or AgentContext(agent_name=agent_name, role="main", depth=0)
        self.max_steps = max(1, max_steps)
        self.enable_subagent = enable_subagent
        self.max_depth = max(0, max_depth)
        self.subagent_max_steps = subagent_max_steps or max_steps
        self.subagent_provider = subagent_provider
        self.subagent_long_term_mode = subagent_long_term_mode
        self.save_subagent_sessions = save_subagent_sessions
        self.enable_memory_tools = enable_memory_tools
        self.memory_tools_read_only = memory_tools_read_only
        self.record_input_messages = record_input_messages
        self.raise_on_error = raise_on_error
        self.auto_compact = auto_compact
        self.compact_threshold_ratio = compact_threshold_ratio
        self.compact_mode = compact_mode
        self.model_profile = resolve_model_profile(
            provider.model,
            custom_context_window=context_window,
            custom_cache_strategy=cache_strategy,
        )
        self.capacity_source = capacity_source
        self.enable_suggestions = enable_suggestions
        self.hooks = list(hooks or [])
        self.agent_profiles: dict[str, AgentProfile] = {p.name: p for p in (agent_profiles or [])}

        self.registry = ToolRegistry(tools)
        if self.enable_memory_tools and self.memory.long_term is not None:
            for mem_tool in create_memory_tools(
                self.memory.long_term,
                read_only=self.memory_tools_read_only,
            ):
                if self.registry.get(mem_tool.name) is None:
                    self.registry.register(mem_tool)

        if self.enable_subagent and self.context.depth < self.max_depth:
            if self.registry.get("run_subagent") is None:
                self.registry.register(create_subagent_tool(list(self.agent_profiles.values())))

        self.session_record = self._init_or_load_session(session_id)

    def _init_or_load_session(self, session_id: str | None) -> SessionRecord:
        if self.session_store is not None and session_id:
            existing = self.session_store.load(session_id)
            if existing is not None:
                self.memory.short_term.load_state(
                    existing.short_term_state,
                    messages=existing.messages,
                )
                if not self.system_prompt and existing.system_prompt:
                    self.system_prompt = existing.system_prompt
                return existing

        sid = session_id or new_id("sess")
        return SessionRecord(
            session_id=sid,
            agent_name=self.context.agent_name,
            role=self.context.role,
            depth=self.context.depth,
            parent=self.context.parent,
            model=self.provider.model,
            system_prompt=self.system_prompt,
        )

    async def _emit_hook(self, method_name: str, *args: Any) -> None:
        for hook in self.hooks:
            fn = getattr(hook, method_name, None)
            if fn is not None:
                await fn(*args)

    def _sync_session_snapshot(self) -> None:
        self.session_record.updated_at = utc_now_iso()
        self.session_record.model = self.provider.model
        self.session_record.system_prompt = self.system_prompt
        self.session_record.messages = [
            m.model_copy(deep=True) for m in self.memory.short_term.messages
        ]
        self.session_record.short_term_state = self.memory.short_term.export_state()

        self_steps = 0
        total_steps = 0
        self_usage = Usage()
        total_usage = Usage()
        for r in self.session_record.runs:
            self_steps += r.self_steps
            total_steps += r.total_steps
            self_usage = self_usage + r.self_usage
            total_usage = total_usage + r.total_usage

        self.session_record.summary = SessionSummary(
            total_runs=len(self.session_record.runs),
            self_steps=self_steps,
            total_steps=total_steps,
            self_usage=self_usage,
            total_usage=total_usage,
        )

    def _persist_session(self) -> None:
        self._sync_session_snapshot()
        if self.session_store is not None:
            self.session_store.save(self.session_record)

    async def _execute_tool_call(
        self, tool_call, run_record, step_index, params,
    ):
        try:
            return await self._dispatch_tool_call(tool_call.model_copy(deep=True), run_record, step_index, params)
        except asyncio.CancelledError:
            execution = self._denied_execution(tool_call, "Cancelled; local worker stopped. Remote side effects may be unknown.")
            execution.error_type = "CancelledError"
            run_record.steps[-1].tool_executions.append(execution)
            self._persist_session()
            await self._emit_hook("on_tool_end", self.context, run_record.run_id, step_index, execution)
            raise

    async def _dispatch_tool_call(
        self,
        tool_call: ToolCall,
        run_record: RunRecord,
        step_index: int,
        params: LLMParams | None,
    ) -> ToolExecutionRecord:
        await self._emit_hook("on_tool_start", self.context, run_record.run_id, step_index, tool_call)
        tool_obj = self.registry.get(tool_call.name)

        deny_reason = await self._check_tool_guards(tool_call, tool_obj, run_record.run_id, step_index)
        if deny_reason is not None:
            execution = self._denied_execution(tool_call, deny_reason)
        elif tool_obj is not None and tool_obj.is_subagent_tool:
            execution = await self._execute_subagent_call(
                tool_call=tool_call,
                run_record=run_record,
                step_index=step_index,
                params=params,
            )
        else:
            async with self._tool_slots:
                lock = self._tool_write_lock if tool_obj and tool_obj.risk != "read" else contextlib.nullcontext()
                async with lock:
                    execution = await self.registry.execute(tool_call)

        await self._emit_hook("on_tool_end", self.context, run_record.run_id, step_index, execution)
        return execution

    async def _check_tool_guards(
        self,
        tool_call: ToolCall,
        tool_obj: Tool | None,
        run_id: str,
        step_index: int,
    ) -> str | None:
        if tool_obj is not None and tool_obj.risk not in {"read", "write", "destructive"}:
            return "Tool has no explicit risk declaration"
        # Parse before approval so the approved payload is the executed payload.
        if tool_call.parsed_arguments is None and not tool_call.parse_error:
            try:
                parsed = json.loads(tool_call.raw_arguments or "{}")
                if not isinstance(parsed, dict):
                    raise ValueError("Expected object arguments")
                tool_call.parsed_arguments = parsed
            except (ValueError, TypeError) as exc:
                return f"Invalid arguments: {exc}"
        approved_payload = tool_call.model_dump_json()
        for hook in self.hooks:
            guard = getattr(hook, "before_tool", None)
            if guard is None:
                continue
            reason = await guard(self.context, run_id, step_index, tool_call, tool_obj)
            if tool_call.model_dump_json() != approved_payload:
                return "Tool arguments changed during authorization"
            if reason:
                return reason
        return None

    def _denied_execution(self, tool_call: ToolCall, reason: str) -> ToolExecutionRecord:
        now = utc_now_iso()
        output = f"Tool call denied: {reason}"
        return ToolExecutionRecord(
            tool_call_id=tool_call.id,
            tool_name=tool_call.name,
            raw_arguments=tool_call.raw_arguments,
            parsed_arguments=tool_call.parsed_arguments,
            output=output,
            output_chars=len(output),
            is_error=True,
            error_type="ToolDenied",
            error_message=reason,
            started_at=now,
            ended_at=now,
            duration_ms=0.0,
        )

    async def _execute_subagent_call(
        self,
        tool_call: ToolCall,
        run_record: RunRecord,
        step_index: int,
        params: LLMParams | None,
    ) -> ToolExecutionRecord:
        started_at = utc_now_iso()
        t0 = time.perf_counter()

        def _err(err_type: str, err_msg: str, parsed_args: dict[str, Any] | None = None) -> ToolExecutionRecord:
            ended_at = utc_now_iso()
            out = f"Error in run_subagent: {err_msg}"
            return ToolExecutionRecord(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                raw_arguments=tool_call.raw_arguments,
                parsed_arguments=parsed_args,
                output=out,
                output_chars=len(out),
                is_error=True,
                error_type=err_type,
                error_message=err_msg,
                started_at=started_at,
                ended_at=ended_at,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        if tool_call.parse_error:
            return _err("JSONDecodeError", tool_call.parse_error)

        raw_dict = tool_call.parsed_arguments
        if raw_dict is None:
            try:
                loaded = json.loads(tool_call.raw_arguments or "{}")
                if not isinstance(loaded, dict):
                    raise ValueError(f"Expected JSON object, got {type(loaded).__name__}")
                raw_dict = loaded
            except Exception as exc:
                return _err(type(exc).__name__, str(exc))

        try:
            args = RunSubagentArgs.model_validate(raw_dict)
        except ValidationError as exc:
            return _err("ValidationError", str(exc), parsed_args=raw_dict)

        child_depth = self.context.depth + 1
        if child_depth > self.max_depth:
            return _err(
                "MaxDepthExceeded",
                f"Sub-agent depth {child_depth} exceeds max_depth={self.max_depth}.",
                parsed_args=raw_dict,
            )

        profile: AgentProfile | None = None
        if args.profile:
            profile = self.agent_profiles.get(args.profile)
            if profile is None:
                available = ", ".join(self.agent_profiles) or "none"
                return _err(
                    "UnknownProfile",
                    f"Unknown sub-agent profile '{args.profile}'. Available: {available}.",
                    parsed_args=raw_dict,
                )

        child_name = args.agent_name or (
            f"{profile.name}_{tool_call.id[-4:]}" if profile else f"subagent_{step_index}_{tool_call.id[-4:]}"
        )
        parent_ref = ParentRef(
            agent_name=self.context.agent_name,
            session_id=self.session_record.session_id,
            run_id=run_record.run_id,
            step_index=step_index,
            tool_call_id=tool_call.id,
        )
        child_ctx = AgentContext(
            agent_name=child_name,
            role="subagent",
            depth=child_depth,
            parent=parent_ref,
        )

        # Build isolated child tool registry preserving privilege boundaries
        can_spawn_more = child_depth < self.max_depth
        allowed_names = args.allowed_tools
        if profile is not None:
            profile_tools = profile.select_tools(self.registry.list_tools())
            allowed_names = [n for n in profile_tools if allowed_names is None or n in allowed_names]
        child_registry = self.registry.subset(
            allowed_names=allowed_names,
            exclude_subagent=not can_spawn_more,
        )
        if self.subagent_long_term_mode == "none":
            child_registry.unregister("search_memory")
            child_registry.unregister("save_memory")
            child_long_term = None
            child_mem_readonly = True
        elif self.subagent_long_term_mode == "readonly":
            child_registry.unregister("save_memory")
            child_long_term = self.memory.long_term
            child_mem_readonly = True
        else:
            child_long_term = self.memory.long_term
            child_mem_readonly = False

        if self.memory_tools_read_only or (profile is not None and profile.read_only):
            child_mem_readonly = True
            child_registry.unregister("save_memory")

        child_memory = MemoryManager(
            working=WorkingMemory(),
            short_term=ShortTermMemory(
                high_watermark_messages=self.memory.short_term.high_watermark_messages,
                low_watermark_messages=self.memory.short_term.low_watermark_messages,
                high_watermark_chars=self.memory.short_term.high_watermark_chars,
                low_watermark_chars=self.memory.short_term.low_watermark_chars,
            ),
            long_term=child_long_term,
            persist_tool_steps=self.memory.persist_tool_steps,
            auto_recall_long_term=self.memory.auto_recall_long_term and (child_long_term is not None),
            long_term_recall_limit=self.memory.long_term_recall_limit,
        )

        child_agent = Agent(
            tool_write_lock=self._tool_write_lock,
            tool_slots=self._tool_slots,
            provider=self.subagent_provider or self.provider,
            system_prompt=(
                args.system_prompt
                or (profile.system_prompt if profile else None)
                or DEFAULT_SUBAGENT_SYSTEM_PROMPT
            ),
            tools=child_registry.list_tools(),
            memory=child_memory,
            session_store=self.session_store if self.save_subagent_sessions else None,
            agent_name=child_name,
            context=child_ctx,
            max_steps=(profile.max_steps if profile and profile.max_steps else self.subagent_max_steps),
            enable_subagent=can_spawn_more,
            max_depth=self.max_depth,
            subagent_max_steps=self.subagent_max_steps,
            subagent_provider=self.subagent_provider,
            subagent_long_term_mode=self.subagent_long_term_mode,
            save_subagent_sessions=self.save_subagent_sessions,
            enable_memory_tools=self.enable_memory_tools and (child_long_term is not None),
            memory_tools_read_only=child_mem_readonly,
            record_input_messages=self.record_input_messages,
            raise_on_error=False,
            hooks=self.hooks,
            context_window=self.model_profile.context_window if not self.subagent_provider else None,
            capacity_source=self.capacity_source if not self.subagent_provider else "catalog_fallback",
            agent_profiles=list(self.agent_profiles.values()),
        )

        child_prompt = args.task
        if args.context:
            child_prompt = f"Context:\n{args.context}\n\nTask:\n{args.task}"

        await self._emit_hook("on_subagent_start", self.context, child_ctx, args.task, tool_call.id)
        child_agent.registry = child_agent.registry.subset(allowed_names=child_registry.names())
        child_result = await child_agent.run(child_prompt, params=params)
        await self._emit_hook(
            "on_subagent_end",
            self.context,
            child_ctx,
            child_result.run_record,
            tool_call.id,
        )

        ended_at = utc_now_iso()
        duration_ms = round((time.perf_counter() - t0) * 1000, 2)
        child_run = child_result.run_record
        is_err = child_run.status == "error"
        output = (
            f"Sub-agent error: {child_run.error}"
            if is_err
            else child_result.final_answer
        )

        return ToolExecutionRecord(
            tool_call_id=tool_call.id,
            tool_name=tool_call.name,
            raw_arguments=tool_call.raw_arguments,
            parsed_arguments=raw_dict,
            output=output,
            output_chars=len(output),
            is_error=is_err,
            error_type="SubagentError" if is_err else None,
            error_message=child_run.error if is_err else None,
            started_at=started_at,
            ended_at=ended_at,
            duration_ms=duration_ms,
            subagent_trace=child_run,
        )

    async def run(self, user_input: str, params: LLMParams | None = None, *, run_id: str | None = None) -> AgentResult:
        lock = getattr(self.session_store, "run_lock", None)
        async with lock(self.session_record.session_id) if lock else contextlib.nullcontext():
            if self.session_store is not None:
                self.session_record = self._init_or_load_session(self.session_record.session_id)
            try:
                return await self._run(user_input, params, run_id=run_id)
            except BaseException as exc:
                # Includes cancellation in start/end hooks and model/tool execution.
                current = next((r for r in reversed(self.session_record.runs) if r.run_id == run_id), None) if run_id else (self.session_record.runs[-1] if self.session_record.runs else None)
                if current is not None and current.ended_at is None:
                    current.status = "cancelled" if isinstance(exc, asyncio.CancelledError) else "error"
                    current.error = type(exc).__name__
                    current.ended_at = utc_now_iso()
                    self.memory.working.clear()
                    self._persist_session()
                    with contextlib.suppress(Exception):
                        await self._emit_hook("on_run_end", self.context, current)
                raise

    async def _run(self, user_input: str, params: LLMParams | None = None, *, run_id: str | None = None) -> AgentResult:
        """Execute one full user turn (Think -> Act -> Observe loop) and persist JSON trace."""
        if (
            self.session_record.title == "New Chat"
            and user_input.strip()
            and self.context.role == "main"
        ):
            clean_title = " ".join(user_input.strip().split())
            self.session_record.title = (
                clean_title[:42] + "..." if len(clean_title) > 42 else clean_title
            )

        run_started = utc_now_iso()
        run_t0 = time.perf_counter()
        run_record = RunRecord(
            run_id=run_id or new_id("run"),
            session_id=self.session_record.session_id,
            agent_name=self.context.agent_name,
            role=self.context.role,
            depth=self.context.depth,
            parent=self.context.parent,
            input=user_input,
            started_at=run_started,
        )
        self.session_record.runs.append(run_record)
        self._persist_session()
        await self._emit_hook("on_run_start", self.context, run_record)

        self.memory.begin_run(user_input)
        tool_schemas = self.registry.to_openai_schemas()
        tool_names = self.registry.names()
        last_known_input_tokens: int | None = None
        if self.session_record.runs:
            for prev_run in reversed(self.session_record.runs[:-1]):
                if prev_run.steps:
                    last_known_input_tokens = prev_run.steps[-1].llm_response.usage.input_tokens or None
                    break

        try:
            for step_index in range(1, self.max_steps + 1):
                step_started = utc_now_iso()
                step_t0 = time.perf_counter()
                await self._emit_hook("on_step_start", self.context, run_record.run_id, step_index)

                if self.auto_compact:
                    compaction = await self.memory.short_term.compact_if_needed(
                        provider=self.provider,
                        system_prompt=self.effective_system_prompt,
                        working_messages=self.memory.working.messages,
                        context_window=self.model_profile.context_window,
                        threshold_ratio=self.compact_threshold_ratio,
                        mode=self.compact_mode,
                        last_known_input_tokens=last_known_input_tokens,
                    )
                    if compaction is not None:
                        self.session_record.compactions.append(compaction)
                        await self._emit_hook("on_compaction", self.context, run_record.run_id, compaction)
                        self._persist_session()

                llm_messages, memory_trace = self.memory.build_llm_messages(self.effective_system_prompt)
                est_tokens = estimate_messages_tokens(llm_messages) + (len(json.dumps(tool_schemas,ensure_ascii=False)) + 3)//4
                ctx_ratio = round(
                    min(1.0, est_tokens / max(1, self.model_profile.context_window)),
                    4,
                )
                req_record = LLMRequestRecord(
                    model=self.provider.model,
                    message_count=len(llm_messages),
                    total_history_messages=memory_trace.short_term_total_messages,
                    trimmed_message_count=memory_trace.short_term_trimmed_messages,
                    context_window=self.model_profile.context_window,
                    context_usage_ratio=ctx_ratio,
                    context_input_tokens=est_tokens,
                    context_measurement="estimate",
                    capacity_source=self.capacity_source,
                    cache_strategy=self.model_profile.cache_strategy,
                    tool_names=list(tool_names),
                    params=params.model_dump() if params else {},
                    input_messages=(
                        [m.to_openai_dict() for m in llm_messages]
                        if self.record_input_messages
                        else None
                    ),
                )

                await self._emit_hook("on_context_usage", self.context, run_record.run_id, step_index, req_record)
                llm_response: LLMResponseRecord = await self.provider.generate(
                    messages=llm_messages,
                    tools=tool_schemas or None,
                    params=params,
                )
                if llm_response.usage.input_tokens > 0:
                    req_record.context_input_tokens = llm_response.usage.input_tokens
                    req_record.context_measurement = "actual"
                    last_known_input_tokens = llm_response.usage.input_tokens
                    req_record.context_usage_ratio = round(
                        min(1.0, llm_response.usage.input_tokens / max(1, self.model_profile.context_window)),
                        4,
                    )
                await self._emit_hook("on_context_usage", self.context, run_record.run_id, step_index, req_record)
                await self._emit_hook("on_llm_end", self.context, run_record.run_id, step_index, llm_response)

                # Record assistant turn in working memory
                self.memory.working.append_message(
                    Message(
                        role="assistant",
                        content=llm_response.content,
                        reasoning_content=llm_response.reasoning_content,
                        response_items=llm_response.response_items,
                        tool_calls=list(llm_response.tool_calls),
                    )
                )

                run_record.self_steps += 1
                run_record.total_steps += 1
                run_record.self_usage = run_record.self_usage + llm_response.usage
                run_record.total_usage = run_record.total_usage + llm_response.usage

                step_record = StepRecord(
                    step_index=step_index, started_at=step_started,
                    memory_trace=memory_trace, llm_request=req_record, llm_response=llm_response,
                )
                run_record.steps.append(step_record)
                self._persist_session()
                executions: list[ToolExecutionRecord] = []
                if llm_response.tool_calls:
                    for tc in llm_response.tool_calls:
                        execution = await self._execute_tool_call(tc, run_record, step_index, params)
                        executions.append(execution)
                        step_record.tool_executions.append(execution)
                        self._persist_session()
                    for ex in executions:
                        self.memory.working.append_message(
                            Message(
                                role="tool",
                                tool_call_id=ex.tool_call_id,
                                name=ex.tool_name,
                                content=ex.output,
                            )
                        )
                        if ex.subagent_trace is not None:
                            run_record.total_steps += ex.subagent_trace.total_steps
                            run_record.total_usage = (
                                run_record.total_usage + ex.subagent_trace.total_usage
                            )
                        if not ex.is_error and ex.output.startswith("{"):
                            try:
                                parsed_out = json.loads(ex.output)
                                if isinstance(parsed_out, dict) and parsed_out.get("download_url") and parsed_out.get("filename"):
                                    run_record.generated_files.append(
                                        {
                                            "filename": parsed_out["filename"],
                                            "download_url": parsed_out["download_url"],
                                            "tool_name": ex.tool_name,
                                        }
                                    )
                            except Exception:
                                pass

                step_ended = utc_now_iso()
                step_record = StepRecord(
                    step_index=step_index,
                    started_at=step_started,
                    ended_at=step_ended,
                    duration_ms=round((time.perf_counter() - step_t0) * 1000, 2),
                    memory_trace=memory_trace,
                    llm_request=req_record,
                    llm_response=llm_response,
                    tool_executions=executions,
                )
                run_record.steps[-1] = step_record
                self._persist_session()

                if not llm_response.tool_calls:
                    run_record.status = "completed"
                    run_record.final_answer = llm_response.content
                    break
            else:
                run_record.status = "max_steps"
                last_text = ""
                if run_record.steps:
                    last_text = run_record.steps[-1].llm_response.content
                run_record.final_answer = last_text or (
                    f"[Stopped after reaching max_steps={self.max_steps}]"
                )

        except Exception as exc:
            run_record.status = "error"
            run_record.error = f"{type(exc).__name__}: {exc}"
            run_record.final_answer = f"Error: {run_record.error}"
            await self._emit_hook("on_error", self.context, run_record.run_id, exc)
            run_record.ended_at = utc_now_iso()
            run_record.duration_ms = round((time.perf_counter() - run_t0) * 1000, 2)
            self.memory.working.clear()
            self._persist_session()
            await self._emit_hook("on_run_end", self.context, run_record)
            if self.raise_on_error:
                raise
            return AgentResult(
                final_answer=run_record.final_answer,
                status=run_record.status,
                session_id=self.session_record.session_id,
                run_record=run_record,
                session_record=self.session_record,
            )

        run_record.ended_at = utc_now_iso()
        run_record.duration_ms = round((time.perf_counter() - run_t0) * 1000, 2)
        self.memory.commit_run(run_record.final_answer)

        if (
            self.enable_suggestions
            and self.context.role == "main"
            and run_record.status == "completed"
        ):
            run_record.suggestions = self._build_follow_up_suggestions(run_record, user_input)
            if run_record.suggestions:
                await self._emit_hook("on_suggestions", self.context, run_record.run_id, run_record.suggestions)

        self._persist_session()
        await self._emit_hook("on_run_end", self.context, run_record)

        return AgentResult(
            final_answer=run_record.final_answer,
            status=run_record.status,
            session_id=self.session_record.session_id,
            run_record=run_record,
            session_record=self.session_record,
        )

    def _build_follow_up_suggestions(self, run_record: RunRecord, user_input: str) -> list[str]:
        """Produce 2-3 zero-latency contextual follow-up suggestions based on run trace."""
        used_tools = {
            ex.tool_name
            for step in run_record.steps
            for ex in step.tool_executions
        }
        suggestions: list[str] = []
        if "run_subagent" in used_tools:
            suggestions.append("把以上子 Agent 的调研结果整理成一份 Word 或 PPT 报告")
            suggestions.append("进一步对比这两部分的优缺点并给出实施建议")
        elif used_tools & {"search_code", "read_repo_file", "list_repo_tree", "list_workspace_repos"}:
            suggestions.append("画出这些仓库模块之间的调用关系图并总结关键入口")
            suggestions.append("检查这些代码里有哪些潜在风险或可优化点")
        elif used_tools & {"analyze_table", "read_excel", "read_pdf", "read_word", "read_ppt"}:
            suggestions.append("根据分析结果生成一份可视化图表 SVG 或 Excel 汇总表")
            suggestions.append("提炼 3 条核心结论并生成汇报 PPT 大纲")
        elif run_record.generated_files:
            suggestions.append("再帮我把核心结论精简成 3 条要点发给团队")
            suggestions.append("记住我习惯用这种格式输出汇报文档")
        else:
            if "记住" not in user_input:
                suggestions.append("把刚才的核心结论整理成表格并生成导出文档")
            suggestions.append("使用并行子 Agent 从不同角度深入分析这个问题")
            suggestions.append("记住我偏好这种回答风格")
        return suggestions[:3]

    def run_sync(self, user_input: str, params: LLMParams | None = None) -> AgentResult:
        """Synchronous convenience wrapper around `await agent.run(...)`."""
        return asyncio.run(self.run(user_input, params=params))
