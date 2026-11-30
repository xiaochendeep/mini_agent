from __future__ import annotations

from pydantic import BaseModel, Field

from .base import Tool


class RunSubagentArgs(BaseModel):
    """Schema for dispatching an isomorphic generic sub-agent."""

    task: str = Field(..., description="Clear, self-contained task description for the sub-agent.")
    system_prompt: str | None = Field(
        default=None,
        description="Optional specialized system prompt defining the sub-agent's role.",
    )
    context: str | None = Field(
        default=None,
        description="Optional concise background extracted from the parent conversation.",
    )
    allowed_tools: list[str] | None = Field(
        default=None,
        description="Optional list of parent tool names this sub-agent may use. Omit to inherit allowed tools.",
    )
    agent_name: str | None = Field(
        default=None,
        description="Optional short descriptive name for tracing (e.g. 'researcher', 'analyst').",
    )


def create_subagent_tool() -> Tool:
    """Create the generic `run_subagent` tool descriptor handled natively by Agent."""

    def _placeholder(**kwargs: object) -> str:
        raise RuntimeError("run_subagent must be dispatched via Agent._execute_subagent_call")

    return Tool(
        name="run_subagent",
        description=(
            "Delegate a focused subtask to an isomorphic generic sub-agent with isolated "
            "working/short-term memory. Useful for independent research, parallel subtasks, or "
            "keeping intermediate tool outputs out of the main context."
        ),
        func=_placeholder,
        parameters_model=RunSubagentArgs,
        timeout=120.0,
        is_subagent_tool=True,
    )
