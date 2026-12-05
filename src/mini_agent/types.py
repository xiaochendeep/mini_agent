from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Optional
from uuid import uuid4

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    """Generate a compact unique identifier with prefix."""
    return f"{prefix}_{uuid4().hex[:12]}"


class Usage(BaseModel):
    """Fine-grained normalized token usage across LLM providers."""

    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    uncached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    output_text_tokens: int = 0
    total_tokens: int = 0
    raw_usage: dict[str, Any] | None = None

    @classmethod
    def from_provider_dict(cls, raw: dict[str, Any] | None) -> Usage:
        """Normalize OpenAI, DeepSeek, Anthropic-proxy, or Gemini-compatible usage payloads."""
        if not raw:
            return cls()

        input_tokens = int(raw.get("prompt_tokens") or raw.get("input_tokens") or 0)
        output_tokens = int(raw.get("completion_tokens") or raw.get("output_tokens") or 0)

        prompt_details = raw.get("prompt_tokens_details") or {}
        completion_details = raw.get("completion_tokens_details") or {}

        cache_read = int(
            prompt_details.get("cached_tokens")
            or raw.get("prompt_cache_hit_tokens")
            or raw.get("cache_read_input_tokens")
            or raw.get("cache_read_tokens")
            or 0
        )
        cache_write = int(
            prompt_details.get("cache_write_tokens")
            or raw.get("cache_creation_input_tokens")
            or raw.get("cache_write_tokens")
            or 0
        )

        if "prompt_cache_miss_tokens" in raw and raw["prompt_cache_miss_tokens"] is not None:
            uncached_input = int(raw["prompt_cache_miss_tokens"])
        else:
            uncached_input = max(0, input_tokens - cache_read - cache_write)

        reasoning = int(
            completion_details.get("reasoning_tokens")
            or raw.get("reasoning_tokens")
            or 0
        )
        output_text = max(0, output_tokens - reasoning)
        total = int(raw.get("total_tokens") or (input_tokens + output_tokens))

        return cls(
            input_tokens=input_tokens,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            uncached_input_tokens=uncached_input,
            output_tokens=output_tokens,
            reasoning_tokens=reasoning,
            output_text_tokens=output_text,
            total_tokens=total,
            raw_usage=dict(raw),
        )

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            uncached_input_tokens=self.uncached_input_tokens + other.uncached_input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            reasoning_tokens=self.reasoning_tokens + other.reasoning_tokens,
            output_text_tokens=self.output_text_tokens + other.output_text_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
            raw_usage=None,
        )


class ToolCall(BaseModel):
    """Structured representation of a tool call requested by an LLM."""

    id: str
    name: str
    raw_arguments: str = "{}"
    parsed_arguments: dict[str, Any] | None = None
    parse_error: str | None = None


class Message(BaseModel):
    """Unified conversation message."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    reasoning_content: str | None = None
    response_items: list[dict[str, Any]] = Field(default_factory=list)
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None
    timestamp: str = Field(default_factory=utc_now_iso)

    def to_openai_dict(self) -> dict[str, Any]:
        """Convert to OpenAI Chat Completions wire message format."""
        if self.role == "assistant" and self.tool_calls:
            payload: dict[str, Any] = {
                "role": "assistant",
                "content": self.content if self.content else None,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": tc.raw_arguments,
                        },
                    }
                    for tc in self.tool_calls
                ],
            }
            return payload

        if self.role == "tool":
            payload = {
                "role": "tool",
                "tool_call_id": self.tool_call_id or "",
                "content": self.content,
            }
            if self.name:
                payload["name"] = self.name
            return payload

        payload = {
            "role": self.role,
            "content": self.content,
        }
        if self.name:
            payload["name"] = self.name
        return payload


class MemoryItem(BaseModel):
    """A persistent long-term memory entry."""

    id: str = Field(default_factory=lambda: new_id("mem"))
    content: str
    category: str = "general"
    tags: list[str] = Field(default_factory=list)
    importance: int = Field(default=3, ge=1, le=5)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class MemoryTrace(BaseModel):
    """Per-step observability snapshot of all 3 memory tiers."""

    short_term_total_messages: int = 0
    short_term_included_messages: int = 0
    short_term_trimmed_messages: int = 0
    watermark_trimmed: bool = False
    working_messages_count: int = 0
    working_scratchpad_keys: list[str] = Field(default_factory=list)
    long_term_recalled: list[dict[str, Any]] = Field(default_factory=list)


class ParentRef(BaseModel):
    """Link from a sub-agent back to the parent step and tool call that spawned it."""

    agent_name: str
    session_id: str
    run_id: str
    step_index: int
    tool_call_id: str


class AgentContext(BaseModel):
    """Execution identity distinguishing main agent and isomorphic sub-agents."""

    agent_name: str = "main"
    role: Literal["main", "subagent"] = "main"
    depth: int = 0
    parent: ParentRef | None = None


class CompactionRecord(BaseModel):
    """Audit record produced when automatic context compaction triggers."""

    id: str = Field(default_factory=lambda: new_id("cmp"))
    timestamp: str = Field(default_factory=utc_now_iso)
    trigger_reason: str = "threshold_80_percent"
    context_window: int
    threshold_ratio: float
    tokens_before: int
    tokens_after: int
    summarized_message_count: int
    kept_message_count: int
    summary_text: str = ""
    mode: Literal["summarize", "watermark_trim"] = "summarize"


class LLMRequestRecord(BaseModel):
    """Metadata and optional payload sent to the LLM for a single step."""

    model: str
    message_count: int
    total_history_messages: int
    trimmed_message_count: int
    context_window: int = 128_000
    context_usage_ratio: float = 0.0
    context_input_tokens: int | None = None
    context_measurement: str = "unknown"
    capacity_source: str = "legacy"
    cache_strategy: str = "implicit_prefix"
    tool_names: list[str] = Field(default_factory=list)
    params: dict[str, Any] = Field(default_factory=dict)
    input_messages: list[dict[str, Any]] | None = None


class LLMResponseRecord(BaseModel):
    """Normalized LLM output and fine-grained usage for a single step."""

    response_id: str | None = None
    model: str = ""
    content: str = ""
    reasoning_content: str | None = None
    response_items: list[dict[str, Any]] = Field(default_factory=list)
    finish_reason: str | None = None
    latency_ms: float = 0.0
    retry_count: int = 0
    usage: Usage = Field(default_factory=Usage)
    tool_calls: list[ToolCall] = Field(default_factory=list)


class ToolExecutionRecord(BaseModel):
    """Detailed execution record for a single tool invocation (including nested sub-agents)."""

    tool_call_id: str
    tool_name: str
    raw_arguments: str = "{}"
    parsed_arguments: dict[str, Any] | None = None
    output: str = ""
    output_chars: int = 0
    is_error: bool = False
    error_type: str | None = None
    error_message: str | None = None
    started_at: str = Field(default_factory=utc_now_iso)
    ended_at: str = Field(default_factory=utc_now_iso)
    duration_ms: float = 0.0
    subagent_trace: Optional["RunRecord"] = None


class StepRecord(BaseModel):
    """Single Think -> Act -> Observe step inside an Agent run."""

    step_index: int
    started_at: str = Field(default_factory=utc_now_iso)
    ended_at: str = Field(default_factory=utc_now_iso)
    duration_ms: float = 0.0
    memory_trace: MemoryTrace = Field(default_factory=MemoryTrace)
    llm_request: LLMRequestRecord
    llm_response: LLMResponseRecord
    tool_executions: list[ToolExecutionRecord] = Field(default_factory=list)


class RunRecord(BaseModel):
    """Full execution trace for one agent.run(...) invocation."""

    run_id: str = Field(default_factory=lambda: new_id("run"))
    session_id: str
    agent_name: str = "main"
    role: Literal["main", "subagent"] = "main"
    depth: int = 0
    parent: ParentRef | None = None
    input: str
    final_answer: str = ""
    status: Literal["queued", "running", "waiting_approval", "cancelling", "completed", "max_steps", "error", "cancelled", "interrupted"] = "running"
    error: str | None = None
    started_at: str = Field(default_factory=utc_now_iso)
    ended_at: str | None = None
    duration_ms: float = 0.0
    self_steps: int = 0
    total_steps: int = 0
    self_usage: Usage = Field(default_factory=Usage)
    total_usage: Usage = Field(default_factory=Usage)
    suggestions: list[str] = Field(default_factory=list)
    generated_files: list[dict[str, Any]] = Field(default_factory=list)
    steps: list[StepRecord] = Field(default_factory=list)


class SessionSummary(BaseModel):
    """Aggregated statistics across all runs in a session."""

    total_runs: int = 0
    self_steps: int = 0
    total_steps: int = 0
    self_usage: Usage = Field(default_factory=Usage)
    total_usage: Usage = Field(default_factory=Usage)


class SessionRecord(BaseModel):
    """Persistent session state and complete run history."""

    session_id: str = Field(default_factory=lambda: new_id("sess"))
    revision: int = Field(default=0, exclude=True)
    title: str = "New Chat"
    agent_name: str = "main"
    role: Literal["main", "subagent"] = "main"
    depth: int = 0
    parent: ParentRef | None = None
    model: str = ""
    system_prompt: str = ""
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    summary: SessionSummary = Field(default_factory=SessionSummary)
    messages: list[Message] = Field(default_factory=list)
    short_term_state: dict[str, Any] = Field(default_factory=dict)
    compactions: list[CompactionRecord] = Field(default_factory=list)
    active_repos: list[str] = Field(default_factory=list)
    active_repo_branches: dict[str, str] = Field(default_factory=dict)
    runs: list[RunRecord] = Field(default_factory=list)


class AgentResult(BaseModel):
    """Top-level return value of Agent.run() / Agent.run_sync()."""

    final_answer: str
    status: str
    session_id: str
    run_record: RunRecord
    session_record: SessionRecord


ToolExecutionRecord.model_rebuild()
StepRecord.model_rebuild()
RunRecord.model_rebuild()
