from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from ..mcp.adapter import build_mcp_tools
from ..mcp.config import McpServerConfig, load_mcp_servers_file
from ..mcp.hub import McpHub
from ..tools.base import Tool
from .base import Plugin, PluginContext, PluginHealth, PluginPermissions


class McpBackedPlugin(Plugin):
    """Base for plugins whose tools come from one or more MCP servers in the shared `McpHub`.

    Subclasses implement `apply_config` (store validated config) and `server_configs`
    (derive the servers to run); connection, tool wrapping and health are handled here.
    """

    def __init__(self) -> None:
        self._hub: McpHub | None = None
        self._servers: dict[str, McpServerConfig] = {}
        self._skipped: dict[str, str] = {}

    def apply_config(self, ctx: PluginContext) -> None:
        return None

    def server_configs(self) -> dict[str, McpServerConfig]:
        raise NotImplementedError

    def tool_prefix(self, server: str) -> str:
        return f"{server}__"

    def server_label(self, server: str) -> str:
        return server

    def _key(self, server: str) -> str:
        return f"{self.id}:{server}"

    async def setup(self, ctx: PluginContext) -> None:
        self.apply_config(ctx)
        self._hub = ctx.mcp_hub or McpHub()
        self._servers = {n: c for n, c in self.server_configs().items() if c.enabled}
        await asyncio.gather(*(self._hub.ensure(self._key(n), c) for n, c in self._servers.items()))

    async def teardown(self) -> None:
        if self._hub is not None:
            await self._hub.stop_prefix(f"{self.id}:")
        self._servers = {}

    def connected_servers(self) -> dict[str, Any]:
        if self._hub is None:
            return {}
        out: dict[str, Any] = {}
        for name in self._servers:
            conn = self._hub.get(self._key(name))
            if conn is not None and conn.is_connected:
                out[name] = conn
        return out

    def get_tools(self, permissions: PluginPermissions) -> list[Tool]:
        if self._hub is None:
            return []
        tools: list[Tool] = []
        for name, conn in self.connected_servers().items():
            cfg = self._servers[name]
            if not permissions.allow_network and cfg.transport != "stdio":
                continue
            tools.extend(
                build_mcp_tools(
                    self._hub,
                    self._key(name),
                    cfg,
                    conn.tools,
                    prefix=self.tool_prefix(name),
                    label=self.server_label(name),
                )
            )
        return tools

    def health(self) -> PluginHealth:
        details: dict[str, Any] = {"servers": {}, "skipped": dict(self._skipped)}
        if self._hub is not None:
            for name in self._servers:
                conn = self._hub.get(self._key(name))
                details["servers"][name] = conn.info() if conn else {"status": "idle"}
        statuses = [s.get("status") for s in details["servers"].values()]
        if not statuses:
            msg = "No MCP servers configured" + (f"; skipped: {', '.join(self._skipped)}" if self._skipped else "")
            return PluginHealth(status="degraded" if self._skipped else "ok", message=msg, details=details)
        connected = statuses.count("connected")
        if connected == len(statuses):
            return PluginHealth(status="ok", message=f"{connected} server(s) connected", details=details)
        if connected == 0:
            return PluginHealth(status="error", message="No MCP server connected", details=details)
        return PluginHealth(status="degraded", message=f"{connected}/{len(statuses)} server(s) connected", details=details)


class McpPluginConfig(BaseModel):
    servers: dict[str, McpServerConfig] = Field(default_factory=dict)
    servers_file: str | None = Field(
        default=None,
        description="Cursor/Claude style mcpServers JSON file. Defaults to $MINI_AGENT_MCP_CONFIG or <data_dir>/mcp_servers.json.",
    )


class McpPlugin(McpBackedPlugin):
    """Generic MCP client: connects any configured MCP servers and exposes their tools."""

    id = "mcp"
    name = "MCP 服务器"
    description = "连接任意 MCP Server（stdio / Streamable HTTP / SSE），工具以 mcp__<server>__<tool> 暴露给 Agent。"
    category = "integration"
    config_model = McpPluginConfig

    def __init__(self) -> None:
        super().__init__()
        self.config = McpPluginConfig()
        self._data_dir = Path(".")

    def apply_config(self, ctx: PluginContext) -> None:
        if isinstance(ctx.config, McpPluginConfig):
            self.config = ctx.config
        self._data_dir = ctx.data_dir

    def servers_file(self) -> Path:
        raw = self.config.servers_file or os.environ.get("MINI_AGENT_MCP_CONFIG")
        return Path(raw).expanduser() if raw else self._data_dir / "mcp_servers.json"

    def server_configs(self) -> dict[str, McpServerConfig]:
        merged = load_mcp_servers_file(self.servers_file())
        merged.update(self.config.servers)
        return merged

    def tool_prefix(self, server: str) -> str:
        return f"mcp__{server}__"

    def system_prompt_fragment(self) -> str | None:
        connected = self.connected_servers()
        if not connected:
            return None
        lines = []
        for name, conn in connected.items():
            desc = self._servers[name].description
            lines.append(f"- {name}: {len(conn.tools)} tools (prefix mcp__{name}__)" + (f" - {desc}" if desc else ""))
        return "[MCP Servers]\nExternal MCP servers are connected; their tools are namespaced by server:\n" + "\n".join(lines)
