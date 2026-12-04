from __future__ import annotations

from pydantic import BaseModel, Field

from ..tools.base import Tool
from ..tools.subagent_tool import AgentProfile
from .base import Plugin, PluginContext, PluginPermissions

BUILTIN_PROFILES: list[AgentProfile] = [
    AgentProfile(
        name="sre_agent",
        description="SRE troubleshooting: correlates Grafana alerts, metrics and logs with local code/config (read-only).",
        system_prompt=(
            "You are an SRE investigator. Work from evidence: check firing alerts first, then Prometheus "
            "metrics around the incident window, then Loki logs, then relevant code or config in the workspace. "
            "Report a timeline, the most likely root cause with supporting queries, impact, and next actions. "
            "Never modify anything."
        ),
        allowed_tools=["grafana__*", "list_dir", "read_file", "grep", "glob_files", "search_code", "read_repo_file", "search_memory"],
        read_only=True,
        max_steps=12,
    ),
    AgentProfile(
        name="cloud_ops_agent",
        description="Multi-cloud inventory and diagnostics across Aliyun/AWS/Tencent/Huawei (read-only).",
        system_prompt=(
            "You are a multi-cloud operations analyst. Inventory and inspect resources using the cloud tools "
            "available to you. Always state cloud, region and resource IDs, never guess identifiers, and return "
            "findings as a concise comparable table followed by risks and recommendations. Do not change resources."
        ),
        allowed_tools=["aliyun*__*", "aws*__*", "tencent*__*", "huawei*__*", "mcp__*", "search_memory"],
        read_only=True,
        max_steps=12,
    ),
]


class AgentProfilesConfig(BaseModel):
    include_builtin: bool = True
    profiles: list[AgentProfile] = Field(default_factory=list, description="Custom preset sub-agents.")


class AgentProfilePlugin(Plugin):
    """Contributes preset specialised sub-agents selectable via run_subagent(profile=...)."""

    id = "agent_profiles"
    name = "Agent 插件（预设子 Agent）"
    description = "提供可复用的专家子 Agent（如 sre_agent、cloud_ops_agent），按工具白名单与只读策略收敛权限。"
    category = "agent"
    config_model = AgentProfilesConfig

    def __init__(self) -> None:
        self.config = AgentProfilesConfig()

    async def setup(self, ctx: PluginContext) -> None:
        if isinstance(ctx.config, AgentProfilesConfig):
            self.config = ctx.config

    def get_tools(self, permissions: PluginPermissions) -> list[Tool]:
        return []

    def agent_profiles(self) -> list[AgentProfile]:
        profiles = {p.name: p for p in (BUILTIN_PROFILES if self.config.include_builtin else [])}
        for p in self.config.profiles:
            profiles[p.name] = p
        return list(profiles.values())

    def system_prompt_fragment(self) -> str | None:
        profiles = self.agent_profiles()
        if not profiles:
            return None
        names = ", ".join(p.name for p in profiles)
        return f"[Preset Sub-Agents] For specialised investigations call run_subagent with profile one of: {names}."
