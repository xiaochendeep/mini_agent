from __future__ import annotations

import asyncio
import inspect
import re
from collections.abc import Callable
from typing import Any, Literal, get_type_hints, overload

from .process import invoke_sync

from pydantic import BaseModel, Field, create_model

ToolRisk = Literal["read", "write", "destructive"]
RISK_ORDER: dict[str, int] = {"read": 0, "write": 1, "destructive": 2}


def risk_at_least(risk: str, threshold: str) -> bool:
    return RISK_ORDER.get(risk, 2) >= RISK_ORDER.get(threshold, 2)


_TOOL_NAME_RE = re.compile(r"[^a-zA-Z0-9_-]")


def sanitize_tool_name(name: str) -> str:
    """Coerce a name into the OpenAI function-name charset (max 64 chars)."""
    return _TOOL_NAME_RE.sub("_", name)[:64]


def _clean_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Strip redundant top-level title keys from Pydantic JSON schema for cleaner LLM prompts."""
    cleaned = dict(schema)
    cleaned.pop("title", None)
    props = cleaned.get("properties")
    if isinstance(props, dict):
        new_props: dict[str, Any] = {}
        for k, v in props.items():
            if isinstance(v, dict):
                v_copy = dict(v)
                v_copy.pop("title", None)
                new_props[k] = v_copy
            else:
                new_props[k] = v
        cleaned["properties"] = new_props
    return cleaned


class Tool:
    """Executable tool wrapping a Python function with Pydantic argument validation."""

    def __init__(
        self,
        name: str,
        description: str,
        func: Callable[..., Any],
        parameters_model: type[BaseModel],
        timeout: float = 30.0,
        is_subagent_tool: bool = False,
        risk: ToolRisk | None = None,
    ) -> None:
        self.name = name
        self.description = description
        self.func = func
        self.parameters_model = parameters_model
        self.timeout = timeout
        self.is_subagent_tool = is_subagent_tool
        self.risk = risk
        self.effect_scope = "external"  # Trusted registration metadata, never model input
        self._is_async = inspect.iscoroutinefunction(func)

    def require_risk(self) -> None:
        if self.risk not in RISK_ORDER:
            raise PermissionError(f"Tool '{self.name}' has no valid explicit risk declaration")

    def renamed(self, new_name: str) -> Tool:
        """Return a shallow copy exposed under a different name."""
        clone = object.__new__(type(self))
        clone.__dict__.update(self.__dict__)
        clone.name = new_name
        return clone

    def to_openai_schema(self) -> dict[str, Any]:
        """Return OpenAI function-calling schema."""
        raw_schema = self.parameters_model.model_json_schema()
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": _clean_json_schema(raw_schema),
            },
        }

    async def invoke(self, arguments: dict[str, Any]) -> Any:
        """Validate arguments and execute the wrapped sync/async function with timeout."""
        self.require_risk()
        validated = self.parameters_model.model_validate(arguments)
        kwargs = {
            field_name: getattr(validated, field_name)
            for field_name in self.parameters_model.model_fields
        }

        async def _call() -> Any:
            if self._is_async:
                return await self.func(**kwargs)
            return await invoke_sync(self.func, **kwargs)

        if self.timeout and self.timeout > 0:
            return await asyncio.wait_for(_call(), timeout=self.timeout)
        return await _call()


class _PassthroughArgs(BaseModel):
    model_config = {"extra": "allow"}


class JsonSchemaTool(Tool):
    """Tool described by a raw JSON Schema (e.g. MCP tools) instead of a Pydantic model.

    `func` receives the argument dict as a single positional parameter.
    """

    def __init__(
        self,
        name: str,
        description: str,
        func: Callable[[dict[str, Any]], Any],
        input_schema: dict[str, Any] | None = None,
        timeout: float = 60.0,
        risk: ToolRisk | None = None,
    ) -> None:
        super().__init__(
            name=name,
            description=description,
            func=func,
            parameters_model=_PassthroughArgs,
            timeout=timeout,
            risk=risk,
        )
        schema = dict(input_schema or {})
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        self.input_schema = _clean_json_schema(schema)

    def to_openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.input_schema,
            },
        }

    def _check_arguments(self, arguments: dict[str, Any]) -> None:
        if not isinstance(arguments, dict):
            raise ValueError(f"Expected JSON object arguments, got {type(arguments).__name__}")
        missing = [k for k in self.input_schema.get("required", []) if k not in arguments]
        if missing:
            raise ValueError(f"Missing required argument(s): {', '.join(missing)}")

    async def invoke(self, arguments: dict[str, Any]) -> Any:
        self.require_risk()
        self._check_arguments(arguments)

        async def _call() -> Any:
            if self._is_async:
                return await self.func(arguments)
            return await invoke_sync(self.func, arguments)

        if self.timeout and self.timeout > 0:
            return await asyncio.wait_for(_call(), timeout=self.timeout)
        return await _call()


def _build_parameters_model(func: Callable[..., Any], tool_name: str) -> type[BaseModel]:
    sig = inspect.signature(func)
    try:
        hints = get_type_hints(func)
    except Exception:
        hints = {}

    fields: dict[str, Any] = {}
    for param_name, param in sig.parameters.items():
        if param.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            continue
        annotation = hints.get(param_name, Any)
        if param.default is inspect.Parameter.empty:
            fields[param_name] = (annotation, Field(...))
        else:
            fields[param_name] = (annotation, Field(default=param.default))

    model_name = f"{tool_name}_Args"
    return create_model(model_name, **fields)


@overload
def tool(func: Callable[..., Any]) -> Tool: ...


@overload
def tool(
    func: None = None,
    *,
    name: str | None = None,
    description: str | None = None,
    timeout: float = 30.0,
    risk: ToolRisk | None = None,
) -> Callable[[Callable[..., Any]], Tool]: ...


def tool(
    func: Callable[..., Any] | None = None,
    *,
    name: str | None = None,
    description: str | None = None,
    timeout: float = 30.0,
    risk: ToolRisk | None = None,
) -> Tool | Callable[[Callable[..., Any]], Tool]:
    """Decorator converting a typed Python function into a mini_agent Tool."""

    def _wrap(fn: Callable[..., Any]) -> Tool:
        tool_name = name or fn.__name__
        doc = inspect.getdoc(fn) or ""
        tool_desc = description or doc or f"Execute {tool_name}"
        params_model = _build_parameters_model(fn, tool_name)
        return Tool(
            name=tool_name,
            description=tool_desc,
            func=fn,
            parameters_model=params_model,
            timeout=timeout,
            risk=risk,
        )

    if func is not None:
        return _wrap(func)
    return _wrap
