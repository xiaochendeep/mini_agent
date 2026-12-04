from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from ..tools.base import ToolRisk

McpTransport = Literal["stdio", "streamable_http", "sse"]

_ENV_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_SECRET_KEY_RE = re.compile(r"(token|secret|password|passwd|key|auth|credential|cookie)", re.IGNORECASE)
MASK = "********"

_TRANSPORT_ALIASES = {
    "stdio": "stdio",
    "http": "streamable_http",
    "streamable_http": "streamable_http",
    "streamable-http": "streamable_http",
    "sse": "sse",
}


class McpServerConfig(BaseModel):
    """One MCP server. Accepts the Cursor/Claude `mcpServers` entry shape (`type` maps to `transport`).

    String values may reference environment variables as `${VAR}`; they are expanded
    at connect time so credentials never need to be written to config files.
    """

    model_config = {"extra": "ignore"}

    transport: McpTransport | None = None
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)

    enabled: bool = True
    description: str = ""
    readonly: bool = Field(default=False, description="Expose only tools whose inferred risk is 'read'.")
    tool_allowlist: list[str] | None = Field(default=None, description="fnmatch patterns; None allows all tools.")
    tool_denylist: list[str] = Field(default_factory=list)
    risk_overrides: dict[str, ToolRisk] = Field(default_factory=dict)
    timeout: float = 60.0
    connect_timeout: float = 30.0

    @model_validator(mode="before")
    @classmethod
    def _map_cursor_type(cls, data: Any) -> Any:
        if isinstance(data, dict) and "type" in data and "transport" not in data:
            data = dict(data)
            data["transport"] = _TRANSPORT_ALIASES.get(str(data.pop("type")).lower(), "stdio")
        return data

    @model_validator(mode="after")
    def _infer_transport(self) -> McpServerConfig:
        if self.transport is None:
            self.transport = "streamable_http" if self.url and not self.command else "stdio"
        return self

    def expanded(self, environ: Mapping[str, str] | None = None) -> McpServerConfig:
        env_src = os.environ if environ is None else environ

        def _sub(value: str) -> str:
            return _ENV_REF_RE.sub(lambda m: env_src.get(m.group(1), ""), value)

        return self.model_copy(
            update={
                "command": _sub(self.command) if self.command else self.command,
                "args": [_sub(a) for a in self.args],
                "env": {k: _sub(v) for k, v in self.env.items()},
                "cwd": _sub(self.cwd) if self.cwd else self.cwd,
                "url": _sub(self.url) if self.url else self.url,
                "headers": {k: _sub(v) for k, v in self.headers.items()},
            }
        )

    def allows_tool(self, tool_name: str) -> bool:
        if any(fnmatchcase(tool_name, p) for p in self.tool_denylist):
            return False
        if self.tool_allowlist is None:
            return True
        return any(fnmatchcase(tool_name, p) for p in self.tool_allowlist)

    def connection_fingerprint(self) -> str:
        """Identity of the fields that require reconnecting when changed."""
        return json.dumps(
            self.model_dump(include={"transport", "command", "args", "env", "cwd", "url", "headers"}),
            sort_keys=True,
        )


def parse_mcp_servers(data: Mapping[str, Any]) -> dict[str, McpServerConfig]:
    """Parse `{"mcpServers": {...}}` (Cursor/Claude format) or a bare `{name: config}` mapping."""
    servers = data.get("mcpServers", data) if isinstance(data, Mapping) else {}
    return {name: McpServerConfig.model_validate(cfg) for name, cfg in servers.items()}


def load_mcp_servers_file(path: str | Path) -> dict[str, McpServerConfig]:
    p = Path(path).expanduser()
    if not p.exists():
        return {}
    return parse_mcp_servers(json.loads(p.read_text(encoding="utf-8")))


def _is_env_ref(value: str) -> bool:
    return bool(_ENV_REF_RE.fullmatch(value.strip()))


def mask_secrets(data: Any) -> Any:
    """Recursively mask literal secret values in env/headers-like dicts (env refs stay visible)."""
    if isinstance(data, dict):
        out: dict[str, Any] = {}
        for k, v in data.items():
            if isinstance(v, str) and _SECRET_KEY_RE.search(str(k)) and v and not _is_env_ref(v):
                out[k] = MASK
            else:
                out[k] = mask_secrets(v)
        return out
    if isinstance(data, list):
        return [mask_secrets(v) for v in data]
    return data


def restore_masked(new: Any, old: Any) -> Any:
    """Replace values the UI sent back as MASK with the previously stored value."""
    if isinstance(new, dict):
        old_d = old if isinstance(old, dict) else {}
        return {k: restore_masked(v, old_d.get(k)) for k, v in new.items()}
    if isinstance(new, list):
        old_l = old if isinstance(old, list) else []
        return [restore_masked(v, old_l[i] if i < len(old_l) else None) for i, v in enumerate(new)]
    if new == MASK and old is not None:
        return old
    return new
