from __future__ import annotations

import os
import sys

from pydantic import BaseModel, Field

from ..mcp.config import McpServerConfig
from .base import PluginContext
from .mcp_plugin import McpBackedPlugin


class CloudPreset(BaseModel):
    """Launch template for a cloud vendor's official MCP server(s)."""

    label: str
    services: dict[str, list[str]] = Field(
        default_factory=dict,
        description="service id -> argv (command + args). Empty means the user must provide `command`.",
    )
    default_services: list[str] = Field(default_factory=list)
    credential_envs: list[str] = Field(default_factory=list)
    region_env: str | None = None
    readonly_env: dict[str, str] = Field(default_factory=dict)
    docs_url: str = ""


def _aws_argv() -> list[str]:
    if sys.platform == "win32":
        return ["uvx", "--from", "awslabs.aws-api-mcp-server@latest", "awslabs.aws-api-mcp-server.exe"]
    return ["uvx", "awslabs.aws-api-mcp-server@latest"]


CLOUD_PRESETS: dict[str, CloudPreset] = {
    "aliyun": CloudPreset(
        label="阿里云",
        services={"ops": ["uvx", "alibaba-cloud-ops-mcp-server@latest"]},
        default_services=["ops"],
        credential_envs=["ALIBABA_CLOUD_ACCESS_KEY_ID", "ALIBABA_CLOUD_ACCESS_KEY_SECRET", "ALIBABA_CLOUD_SECURITY_TOKEN"],
        docs_url="https://github.com/aliyun/alibaba-cloud-ops-mcp-server",
    ),
    "aws": CloudPreset(
        label="AWS",
        services={"api": _aws_argv()},
        default_services=["api"],
        credential_envs=[
            "AWS_PROFILE",
            "AWS_API_MCP_PROFILE_NAME",
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_SESSION_TOKEN",
        ],
        region_env="AWS_REGION",
        readonly_env={"READ_OPERATIONS_ONLY": "true"},
        docs_url="https://awslabs.github.io/mcp/servers/aws-api-mcp-server",
    ),
    "tencent": CloudPreset(
        label="腾讯云",
        services={
            "cvm": ["uvx", "mcp-server-cvm"],
            "tat": ["uvx", "mcp-server-tat"],
            "as": ["uvx", "mcp-server-as"],
        },
        default_services=["cvm"],
        credential_envs=["TENCENTCLOUD_SECRET_ID", "TENCENTCLOUD_SECRET_KEY"],
        region_env="TENCENTCLOUD_REGION",
        docs_url="https://github.com/TencentCloudCommunity/mcp-server",
    ),
    "huawei": CloudPreset(
        label="华为云",
        credential_envs=["HUAWEICLOUD_ACCESS_KEY", "HUAWEICLOUD_SECRET_KEY"],
        region_env="HUAWEICLOUD_REGION",
        readonly_env={"HUAWEICLOUD_MCP_READ_ONLY": "true"},
        docs_url="https://github.com/huaweicloud/huaweicloud-mcp",
    ),
}


class CloudConfig(BaseModel):
    enabled: bool = False
    region: str | None = None
    readonly: bool = Field(default=True, description="Expose only read tools and set the vendor's read-only flag.")
    services: list[str] | None = Field(default=None, description="Preset services to launch (vendor specific).")
    command: str | None = Field(default=None, description="Custom launch command (overrides the preset).")
    args: list[str] = Field(default_factory=list)
    cwd: str | None = None
    url: str | None = Field(default=None, description="Remote/hosted MCP endpoint instead of a local process.")
    headers: dict[str, str] = Field(default_factory=dict)
    extra_env: dict[str, str] = Field(default_factory=dict, description="Additional env; use ${VAR} for secrets.")
    tool_allowlist: list[str] | None = None
    timeout: float = 120.0


def _default_clouds() -> dict[str, CloudConfig]:
    return {cid: CloudConfig() for cid in CLOUD_PRESETS}


class MultiCloudConfig(BaseModel):
    clouds: dict[str, CloudConfig] = Field(default_factory=_default_clouds)


class MultiCloudPlugin(McpBackedPlugin):
    """Multi-cloud operations via vendors' official MCP servers; read-only by default."""

    id = "multicloud"
    name = "多云运维"
    description = "接入阿里云 / AWS / 腾讯云 / 华为云官方 MCP Server，统一查询与管理云资源；凭证仅从环境变量读取，默认只读。"
    category = "cloud"
    enabled_by_default = False
    config_model = MultiCloudConfig

    def __init__(self) -> None:
        super().__init__()
        self.config = MultiCloudConfig()
        self._server_cloud: dict[str, str] = {}

    def apply_config(self, ctx: PluginContext) -> None:
        if isinstance(ctx.config, MultiCloudConfig):
            self.config = ctx.config

    def _cloud_env(self, cloud_id: str, preset: CloudPreset, cc: CloudConfig) -> dict[str, str]:
        env = {name: f"${{{name}}}" for name in preset.credential_envs if name in os.environ}
        if preset.region_env:
            if cc.region:
                env[preset.region_env] = cc.region
            elif preset.region_env in os.environ:
                env[preset.region_env] = f"${{{preset.region_env}}}"
        if cc.readonly:
            env.update(preset.readonly_env)
        env.update(cc.extra_env)
        return env

    def server_configs(self) -> dict[str, McpServerConfig]:
        servers: dict[str, McpServerConfig] = {}
        skipped: dict[str, str] = {}
        self._server_cloud = {}
        for cloud_id, cc in self.config.clouds.items():
            if not cc.enabled:
                continue
            preset = CLOUD_PRESETS.get(cloud_id)
            if preset is None and not (cc.command or cc.url):
                skipped[cloud_id] = "unknown cloud without custom command/url"
                continue
            preset = preset or CloudPreset(label=cloud_id)
            common = {
                "readonly": cc.readonly,
                "tool_allowlist": cc.tool_allowlist,
                "timeout": cc.timeout,
                "connect_timeout": 120.0,
            }
            region_note = f" region={cc.region}" if cc.region else ""

            if cc.url:
                servers[cloud_id] = McpServerConfig(
                    url=cc.url, headers=cc.headers, description=f"{preset.label}{region_note}", **common
                )
                self._server_cloud[cloud_id] = cloud_id
                continue

            env = self._cloud_env(cloud_id, preset, cc)
            if cc.command:
                servers[cloud_id] = McpServerConfig(
                    command=cc.command, args=cc.args, cwd=cc.cwd, env=env,
                    description=f"{preset.label}{region_note}", **common,
                )
                self._server_cloud[cloud_id] = cloud_id
                continue

            if not preset.services:
                skipped[cloud_id] = f"{preset.label} has no installable preset; set `command` (see {preset.docs_url})"
                continue
            for svc in cc.services or preset.default_services:
                argv = preset.services.get(svc)
                if argv is None:
                    skipped[f"{cloud_id}_{svc}"] = f"unknown service '{svc}' for {preset.label}"
                    continue
                name = cloud_id if len(preset.services) == 1 else f"{cloud_id}_{svc}"
                servers[name] = McpServerConfig(
                    command=argv[0], args=argv[1:], cwd=cc.cwd, env=env,
                    description=f"{preset.label} {svc}{region_note}", **common,
                )
                self._server_cloud[name] = cloud_id
        self._skipped = skipped
        return servers

    def server_label(self, server: str) -> str:
        cloud_id = self._server_cloud.get(server, server)
        preset = CLOUD_PRESETS.get(cloud_id)
        return f"{preset.label if preset else cloud_id}:{server}"

    def system_prompt_fragment(self) -> str | None:
        connected = self.connected_servers()
        if not connected:
            return None
        lines = []
        for name in connected:
            cfg = self._servers[name]
            mode = "read-only" if cfg.readonly else "read-write (requires approval)"
            lines.append(f"- {name}__*: {cfg.description} [{mode}]")
        return (
            "[Multi-Cloud Operations]\n" + "\n".join(lines) + "\n"
            "Rules: always list/describe resources before proposing changes; state cloud, account/region and "
            "resource IDs explicitly; never guess IDs; summarize cross-cloud results in one comparable table."
        )
