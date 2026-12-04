from __future__ import annotations

import asyncio

import pytest

from mini_agent import ToolCall, ToolRegistry, tool


@tool(risk="read")
def add(a: int, b: int = 10) -> int:
    """Add two integers."""
    return a + b


@tool(name="async_echo", timeout=0.05, risk="read")
async def slow_or_echo(text: str, delay: float = 0.0) -> dict[str, str]:
    """Echo text after optional delay."""
    if delay > 0:
        await asyncio.sleep(delay)
    return {"echo": text}


@tool(risk="read")
def explode(reason: str) -> str:
    """Always raises ValueError."""
    raise ValueError(reason)


def test_tool_schema_generation():
    schema = add.to_openai_schema()
    assert schema["type"] == "function"
    fn = schema["function"]
    assert fn["name"] == "add"
    assert "Add two integers." in fn["description"]
    assert fn["parameters"]["required"] == ["a"]
    assert "b" in fn["parameters"]["properties"]


@pytest.mark.asyncio
async def test_registry_execution_and_error_capture():
    reg = ToolRegistry([add, slow_or_echo, explode])

    ok = await reg.execute(ToolCall(id="c1", name="add", raw_arguments='{"a": 5}', parsed_arguments={"a": 5}))
    assert not ok.is_error
    assert ok.output == "15"
    assert ok.output_chars == 2

    async_ok = await reg.execute(
        ToolCall(id="c2", name="async_echo", raw_arguments='{"text": "hello"}', parsed_arguments={"text": "hello"})
    )
    assert not async_ok.is_error
    assert '"echo": "hello"' in async_ok.output

    # Validation error captured without crashing
    val_err = await reg.execute(
        ToolCall(id="c3", name="add", raw_arguments='{"a": "not_int"}', parsed_arguments={"a": "not_int"})
    )
    assert val_err.is_error
    assert val_err.error_type == "ValidationError"

    # Unknown tool captured
    unk = await reg.execute(ToolCall(id="c4", name="missing_tool", raw_arguments="{}"))
    assert unk.is_error
    assert unk.error_type == "UnknownTool"

    # Timeout captured
    timeout_err = await reg.execute(
        ToolCall(
            id="c5",
            name="async_echo",
            raw_arguments='{"text": "x", "delay": 0.3}',
            parsed_arguments={"text": "x", "delay": 0.3},
        )
    )
    assert timeout_err.is_error
    assert timeout_err.error_type == "TimeoutError"

    # Arbitrary runtime error captured
    boom = await reg.execute(
        ToolCall(id="c6", name="explode", raw_arguments='{"reason": "bad"}', parsed_arguments={"reason": "bad"})
    )
    assert boom.is_error
    assert boom.error_type == "ValueError"
    assert "bad" in boom.output
