from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from typing import Any, get_type_hints, overload

from pydantic import BaseModel, Field, create_model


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
    ) -> None:
        self.name = name
        self.description = description
        self.func = func
        self.parameters_model = parameters_model
        self.timeout = timeout
        self.is_subagent_tool = is_subagent_tool
        self._is_async = inspect.iscoroutinefunction(func)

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
        validated = self.parameters_model.model_validate(arguments)
        kwargs = {
            field_name: getattr(validated, field_name)
            for field_name in self.parameters_model.model_fields
        }

        async def _call() -> Any:
            if self._is_async:
                return await self.func(**kwargs)
            return await asyncio.to_thread(self.func, **kwargs)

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
) -> Callable[[Callable[..., Any]], Tool]: ...


def tool(
    func: Callable[..., Any] | None = None,
    *,
    name: str | None = None,
    description: str | None = None,
    timeout: float = 30.0,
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
        )

    if func is not None:
        return _wrap(func)
    return _wrap
