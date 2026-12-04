from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from ..tools.base import JsonSchemaTool, Tool, ToolRisk, sanitize_tool_name
from .config import McpServerConfig

if TYPE_CHECKING:
    from .hub import McpHub

MAX_OUTPUT_CHARS = 60_000

_READ_VERBS = {
    "get", "list", "describe", "search", "query", "read", "fetch", "find", "show",
    "view", "lookup", "count", "check", "inspect", "explain", "browse", "stat", "stats",
}
_DESTRUCTIVE_VERBS = {
    "delete", "remove", "terminate", "destroy", "drop", "purge", "stop", "reboot",
    "restart", "kill", "release", "detach", "revoke", "reset", "rm", "uninstall",
}
_WORD_SPLIT = re.compile(r"[^a-zA-Z0-9]+|(?<=[a-z])(?=[A-Z])")


class McpToolError(RuntimeError):
    """Raised when an MCP server reports `isError` for a tool call."""


def infer_risk(mcp_tool: Any, overrides: dict[str, ToolRisk] | None = None) -> ToolRisk:
    """Map MCP tool annotations to a risk level, falling back to a verb heuristic on the name."""
    name = getattr(mcp_tool, "name", "")
    if overrides and name in overrides:
        return overrides[name]
    ann = getattr(mcp_tool, "annotations", None)
    if ann is not None:
        if getattr(ann, "read_only_hint", None) is True:
            return "read"
        destructive = getattr(ann, "destructive_hint", None)
        if destructive is True:
            return "destructive"
        if destructive is False:
            return "write"
    words = [w.lower() for w in _WORD_SPLIT.split(name) if w]
    if words and words[0] in _DESTRUCTIVE_VERBS:
        return "destructive"
    if words and words[0] in _READ_VERBS:
        return "read"
    if any(w in _DESTRUCTIVE_VERBS for w in words):
        return "destructive"
    return "write"


def format_call_result(result: Any) -> str:
    """Render a CallToolResult as text for the LLM; raise McpToolError when the server flagged an error."""
    parts: list[str] = []
    for block in getattr(result, "content", None) or []:
        btype = getattr(block, "type", "")
        if btype == "text":
            parts.append(block.text)
        elif btype in ("image", "audio"):
            parts.append(f"[{btype} content: {getattr(block, 'mime_type', 'unknown')}]")
        elif btype == "resource":
            res = getattr(block, "resource", None)
            text = getattr(res, "text", None)
            parts.append(text if text is not None else f"[resource: {getattr(res, 'uri', '')}]")
        elif btype == "resource_link":
            parts.append(f"[resource link: {getattr(block, 'uri', '')}]")
        else:
            parts.append(str(block))

    structured = getattr(result, "structured_content", None)
    text = "\n".join(p for p in parts if p)
    if structured is not None and not text:
        text = json.dumps(structured, ensure_ascii=False)

    if len(text) > MAX_OUTPUT_CHARS:
        text = text[:MAX_OUTPUT_CHARS] + f"\n...[truncated {len(text) - MAX_OUTPUT_CHARS} chars]"
    if getattr(result, "is_error", False):
        raise McpToolError(text or "MCP tool reported an error")
    return text


def build_mcp_tools(
    hub: McpHub,
    key: str,
    config: McpServerConfig,
    mcp_tools: list[Any],
    prefix: str,
    label: str | None = None,
) -> list[Tool]:
    """Wrap a server's MCP tools as `JsonSchemaTool`s named `{prefix}{tool}`, honoring allow/deny/readonly."""
    tools: list[Tool] = []
    for mt in mcp_tools:
        if not config.allows_tool(mt.name):
            continue
        risk = infer_risk(mt, config.risk_overrides)
        if config.readonly and risk != "read":
            continue

        async def _call(arguments: dict[str, Any], _remote: str = mt.name) -> str:
            conn = await hub.ensure(key, config)
            result = await conn.call_tool(_remote, arguments, timeout=config.timeout)
            return format_call_result(result)

        desc = (mt.description or mt.title or mt.name).strip()
        tools.append(
            JsonSchemaTool(
                name=sanitize_tool_name(f"{prefix}{mt.name}"),
                description=f"[{label or key}] {desc}"[:1024],
                func=_call,
                input_schema=mt.input_schema,
                timeout=config.timeout + 5,
                risk=risk,
            )
        )
    return tools
