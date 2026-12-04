from __future__ import annotations

import os
from typing import Literal

from pydantic import BaseModel, Field

from ..mcp.config import McpServerConfig
from .base import PluginContext
from .mcp_plugin import McpBackedPlugin

GRAFANA_READ_TOOL_PATTERNS = [
    "search_*",
    "get_*",
    "list_*",
    "query_*",
    "find_*",
    "fetch_*",
    "generate_deeplink",
]


class GrafanaConfig(BaseModel):
    url: str = Field(
        default_factory=lambda: os.environ.get("GRAFANA_URL", "http://localhost:3000"),
        description="Grafana base URL passed to mcp-grafana as GRAFANA_URL.",
    )
    token_env: str = Field(
        default="GRAFANA_SERVICE_ACCOUNT_TOKEN",
        description="Name of the environment variable holding the service account token (never stored in config).",
    )
    launch: Literal["binary", "docker", "remote"] = "binary"
    command: str = Field(default="mcp-grafana", description="Binary path when launch=binary.")
    docker_image: str = "mcp/grafana"
    remote_url: str | None = Field(
        default=None,
        description="Running mcp-grafana endpoint when launch=remote, e.g. http://localhost:8000/mcp.",
    )
    remote_headers: dict[str, str] = Field(default_factory=dict)
    allow_write: bool = Field(default=False, description="Expose write tools (dashboards, annotations, incidents).")
    extra_read_tools: list[str] = Field(default_factory=list, description="Extra tool name patterns to allow in read-only mode.")
    timeout: float = 60.0


class GrafanaPlugin(McpBackedPlugin):
    """Grafana observability queries (dashboards, Prometheus, Loki, alerts) through grafana/mcp-grafana."""

    id = "grafana"
    name = "Grafana 监控查询"
    description = "通过官方 mcp-grafana 查询看板、Prometheus 指标、Loki 日志与告警规则，默认只读。"
    category = "observability"
    enabled_by_default = False
    config_model = GrafanaConfig

    def __init__(self) -> None:
        super().__init__()
        self.config = GrafanaConfig()

    def apply_config(self, ctx: PluginContext) -> None:
        if isinstance(ctx.config, GrafanaConfig):
            self.config = ctx.config

    def server_configs(self) -> dict[str, McpServerConfig]:
        cfg = self.config
        read_only = not cfg.allow_write
        common = {
            "description": f"Grafana at {cfg.url}",
            "timeout": cfg.timeout,
            "readonly": read_only,
            "tool_allowlist": (GRAFANA_READ_TOOL_PATTERNS + cfg.extra_read_tools) if read_only else None,
            "risk_overrides": {"generate_deeplink": "read"},
        }
        if cfg.launch == "remote":
            if not cfg.remote_url:
                self._skipped = {"grafana": "launch=remote requires remote_url"}
                return {}
            self._skipped = {}
            return {"grafana": McpServerConfig(url=cfg.remote_url, headers=cfg.remote_headers, **common)}

        env = {"GRAFANA_URL": cfg.url, "GRAFANA_SERVICE_ACCOUNT_TOKEN": f"${{{cfg.token_env}}}"}
        flags = ["--disable-write"] if read_only else []
        if cfg.launch == "docker":
            command = "docker"
            args = [
                "run", "--rm", "-i",
                "-e", "GRAFANA_URL",
                "-e", "GRAFANA_SERVICE_ACCOUNT_TOKEN",
                cfg.docker_image, "--transport", "stdio", *flags,
            ]
        else:
            command = cfg.command
            args = ["--transport", "stdio", *flags]
        self._skipped = {}
        return {"grafana": McpServerConfig(command=command, args=args, env=env, **common)}

    def tool_prefix(self, server: str) -> str:
        return "grafana__"

    def server_label(self, server: str) -> str:
        return "Grafana"

    def system_prompt_fragment(self) -> str | None:
        if not self.connected_servers():
            return None
        mode = "read-write" if self.config.allow_write else "read-only"
        return (
            f"[Grafana Observability] Connected to {self.config.url} ({mode}); tools are prefixed grafana__.\n"
            "When troubleshooting: 1) check firing alerts / alert rules, 2) query Prometheus metrics around the "
            "incident window, 3) query Loki logs for errors, then correlate. Always state the time range and "
            "datasource used, and include dashboard links (generate_deeplink) in the answer."
        )
