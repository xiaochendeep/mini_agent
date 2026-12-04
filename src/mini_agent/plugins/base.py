from __future__ import annotations

import os
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from ..hooks import AgentHook
from ..tools.base import Tool
from ..tools.subagent_tool import AgentProfile

if TYPE_CHECKING:
    from ..mcp.hub import McpHub


class PluginPermissions(BaseModel):
    """Unified permission & directory boundary passed to all plugins."""

    file_access: Literal["readonly", "workspace_rw", "ask"] = "workspace_rw"
    allow_code_exec: bool = False
    allow_network: bool = True
    workspace_root: Path = Path(".")
    exports_dir: Path = Path("./exports")
    repos_dir: Path = Path("./repos")


def safe_resolve_path(base_dir: Path, user_path: str, allow_absolute_inside: bool = False) -> Path:
    """Resolve user_path strictly inside base_dir (prevents directory traversal)."""
    root = base_dir.resolve()
    raw = Path(user_path)
    if raw.is_absolute():
        candidate = raw.resolve()
    else:
        candidate = (root / raw).resolve()

    if candidate == root or root in candidate.parents:
        return candidate

    if allow_absolute_inside:
        return candidate

    raise ValueError(f"Access denied: path '{user_path}' is outside allowed root '{root}'.")


def safe_export_filename(filename: str, default_ext: str) -> str:
    """Sanitize a generated export filename."""
    clean = Path(filename.strip()).name
    if not clean:
        clean = f"output{default_ext}"
    if not clean.lower().endswith(default_ext.lower()):
        clean = f"{clean}{default_ext}"
    return clean


class PluginContext:
    """Runtime context handed to `Plugin.setup`: permissions, validated config and shared services."""

    def __init__(
        self,
        permissions: PluginPermissions,
        config: BaseModel | None = None,
        data_dir: Path = Path("."),
        mcp_hub: McpHub | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        self.permissions = permissions
        self.config = config
        self.data_dir = Path(data_dir)
        self.mcp_hub = mcp_hub
        self._env = env

    def secret(self, env_name: str, default: str = "") -> str:
        """Read a credential from the environment; plugins never persist secrets to config files."""
        source = self._env if self._env is not None else os.environ
        return source.get(env_name, default)


class AssembleRequest(BaseModel):
    """Per-conversation inputs used when binding plugins to a single Agent run."""

    model_config = {"arbitrary_types_allowed": True}

    permissions: PluginPermissions = Field(default_factory=PluginPermissions)
    active_repos: list[str] | None = None


class PluginHealth(BaseModel):
    status: Literal["ok", "degraded", "error", "stopped"] = "ok"
    message: str = ""
    details: dict[str, Any] = Field(default_factory=dict)


class Plugin(ABC):
    """Base interface for toggleable mini_agent capability plugins.

    Only `get_tools` is required; lifecycle, hooks, prompt fragments and agent
    profiles are optional extension points with no-op defaults.
    """

    id: str
    name: str
    description: str
    category: str = "general"
    enabled_by_default: bool = True
    config_model: type[BaseModel] | None = None

    async def setup(self, ctx: PluginContext) -> None:
        """Acquire long-lived resources (connections, subprocesses). Called once per enable."""
        return None

    async def teardown(self) -> None:
        """Release resources acquired in `setup`."""
        return None

    def for_request(self, request: AssembleRequest) -> Plugin:
        """Return the instance to use for one conversation (override for request-scoped state)."""
        return self

    @abstractmethod
    def get_tools(self, permissions: PluginPermissions) -> list[Tool]:
        """Return tools exposed by this plugin under the active permission policy."""

    def get_hooks(self) -> list[AgentHook]:
        return []

    def system_prompt_fragment(self) -> str | None:
        return None

    def agent_profiles(self) -> list[AgentProfile]:
        return []

    def health(self) -> PluginHealth:
        return PluginHealth()
