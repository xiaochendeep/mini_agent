from __future__ import annotations

from fnmatch import fnmatchcase

from pydantic import BaseModel, Field

from .base import Tool, risk_at_least


class AgentProfile(BaseModel):
    """Preset specialised sub-agent contributed by a plugin."""

    name: str
    description: str = ""
    system_prompt: str
    allowed_tools: list[str] = Field(
        default_factory=list,
        description="Tool names or fnmatch patterns (e.g. 'grafana__*'). Empty means inherit all parent tools.",
    )
    read_only: bool = Field(
        default=True,
        description="Restrict the sub-agent to tools whose risk level is 'read'.",
    )
    max_steps: int | None = None

    def select_tools(self, tools: list[Tool]) -> list[str]:
        selected: list[str] = []
        for t in tools:
            if t.is_subagent_tool:
                continue
            if self.read_only and risk_at_least(t.risk, "write"):
                continue
            if self.allowed_tools and not any(fnmatchcase(t.name, p) for p in self.allowed_tools):
                continue
            selected.append(t.name)
        return selected


class RunSubagentArgs(BaseModel):
    """Schema for dispatching an isomorphic generic sub-agent."""

    task: str = Field(..., description="Clear, self-contained task description for the sub-agent.")
    profile: str | None = Field(
        default=None,
        description="Optional preset sub-agent profile name. The profile defines role prompt and tool scope.",
    )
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


def create_subagent_tool(profiles: list[AgentProfile] | None = None) -> Tool:
    """Create the generic `run_subagent` tool descriptor handled natively by Agent."""

    def _placeholder(**kwargs: object) -> str:
        raise RuntimeError("run_subagent must be dispatched via Agent._execute_subagent_call")

    description = (
        "Delegate a focused subtask to an isomorphic generic sub-agent with isolated "
        "working/short-term memory. Useful for independent research, parallel subtasks, or "
        "keeping intermediate tool outputs out of the main context."
    )
    if profiles:
        lines = "\n".join(f"- {p.name}: {p.description}" for p in profiles)
        description += f"\nAvailable preset profiles (pass as `profile`):\n{lines}"

    return Tool(
        name="run_subagent",
        description=description,
        func=_placeholder,
        parameters_model=RunSubagentArgs,
        timeout=120.0,
        is_subagent_tool=True,
        risk="read",
    )
