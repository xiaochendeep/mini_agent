from __future__ import annotations

import json
import time
from typing import Any

from pydantic import BaseModel, ValidationError

from ..types import ToolCall, ToolExecutionRecord, utc_now_iso
from .base import Tool


def _serialize_output(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, BaseModel):
        return value.model_dump_json()
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


class ToolRegistry:
    """Registry managing available tools and safe execution with structured error reporting."""

    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        for t in tools or []:
            self.register(t)

    def register(self, tool_obj: Tool) -> None:
        self._tools[tool_obj.name] = tool_obj

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def list_tools(self) -> list[Tool]:
        return list(self._tools.values())

    def names(self) -> list[str]:
        return list(self._tools.keys())

    def to_openai_schemas(self) -> list[dict[str, Any]]:
        return [t.to_openai_schema() for t in self._tools.values() if t.risk in {"read", "write", "destructive"}]

    def subset(
        self,
        allowed_names: list[str] | None = None,
        exclude_subagent: bool = False,
    ) -> ToolRegistry:
        """Create a filtered registry preserving privilege boundaries."""
        allowed_set = set(allowed_names) if allowed_names is not None else None
        selected: list[Tool] = []
        for t in self._tools.values():
            if exclude_subagent and t.is_subagent_tool:
                continue
            if allowed_set is not None and t.name not in allowed_set:
                continue
            selected.append(t)
        return ToolRegistry(selected)

    async def execute(self, tool_call: ToolCall) -> ToolExecutionRecord:
        """Validate arguments, run tool safely, and capture any error as structured output."""
        started_at = utc_now_iso()
        t0 = time.perf_counter()

        def _finish(
            output: str,
            is_error: bool = False,
            error_type: str | None = None,
            error_message: str | None = None,
            parsed_args: dict[str, Any] | None = tool_call.parsed_arguments,
        ) -> ToolExecutionRecord:
            ended_at = utc_now_iso()
            duration_ms = round((time.perf_counter() - t0) * 1000, 2)
            return ToolExecutionRecord(
                tool_call_id=tool_call.id,
                tool_name=tool_call.name,
                raw_arguments=tool_call.raw_arguments,
                parsed_arguments=parsed_args,
                output=output,
                output_chars=len(output),
                is_error=is_error,
                error_type=error_type,
                error_message=error_message,
                started_at=started_at,
                ended_at=ended_at,
                duration_ms=duration_ms,
            )

        tool_obj = self._tools.get(tool_call.name)
        if tool_obj is None:
            msg = f"Unknown tool '{tool_call.name}'. Available tools: {', '.join(self.names()) or 'none'}."
            return _finish(output=f"Error: {msg}", is_error=True, error_type="UnknownTool", error_message=msg)

        if tool_call.parse_error:
            return _finish(
                output=f"Error parsing JSON arguments for '{tool_call.name}': {tool_call.parse_error}",
                is_error=True,
                error_type="JSONDecodeError",
                error_message=tool_call.parse_error,
            )

        args = tool_call.parsed_arguments
        if args is None:
            try:
                loaded = json.loads(tool_call.raw_arguments or "{}")
                if not isinstance(loaded, dict):
                    raise ValueError(f"Expected JSON object, got {type(loaded).__name__}")
                args = loaded
            except Exception as exc:
                return _finish(
                    output=f"Error parsing JSON arguments for '{tool_call.name}': {exc}",
                    is_error=True,
                    error_type=type(exc).__name__,
                    error_message=str(exc),
                )

        try:
            raw_result = await tool_obj.invoke(args)
            output = _serialize_output(raw_result)
            return _finish(output=output, parsed_args=args)
        except ValidationError as exc:
            err_msg = str(exc)
            return _finish(
                output=f"Validation error for tool '{tool_call.name}': {err_msg}",
                is_error=True,
                error_type="ValidationError",
                error_message=err_msg,
                parsed_args=args,
            )
        except TimeoutError:
            err_msg = f"Tool '{tool_call.name}' timed out after {tool_obj.timeout}s"
            return _finish(
                output=f"Error: {err_msg}",
                is_error=True,
                error_type="TimeoutError",
                error_message=err_msg,
                parsed_args=args,
            )
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            return _finish(
                output=f"Tool '{tool_call.name}' failed: {err_msg}",
                is_error=True,
                error_type=type(exc).__name__,
                error_message=str(exc),
                parsed_args=args,
            )
