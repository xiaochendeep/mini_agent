from __future__ import annotations

from mini_agent import (
    JsonLongTermMemory,
    MemoryManager,
    Message,
    ShortTermMemory,
    ToolCall,
)


def test_short_term_atomic_blocks_and_watermark_stability():
    stm = ShortTermMemory(high_watermark_messages=6, low_watermark_messages=3)

    # Turn 1: user + assistant(tool_calls) + 2 tool results (4 messages)
    stm.append(Message(role="user", content="u1"))
    stm.append(
        Message(
            role="assistant",
            content="",
            tool_calls=[
                ToolCall(id="t1", name="fn", raw_arguments="{}"),
                ToolCall(id="t2", name="fn", raw_arguments="{}"),
            ],
        )
    )
    stm.append(Message(role="tool", tool_call_id="t1", name="fn", content="r1"))
    stm.append(Message(role="tool", tool_call_id="t2", name="fn", content="r2"))
    stm.append(Message(role="assistant", content="a1"))  # total 5 <= high(6)

    ctx, total, trimmed, trimmed_now = stm.build_context()
    assert len(ctx) == 5
    assert total == 5
    assert trimmed == 0
    assert trimmed_now is False

    # Add 1 more -> 6 <= 6, prefix still completely untouched!
    stm.append(Message(role="user", content="u2"))
    ctx2, _, trimmed2, trimmed_now2 = stm.build_context()
    assert len(ctx2) == 6
    assert trimmed2 == 0
    assert trimmed_now2 is False

    # Add 1 more -> 7 > 6, triggers batch trim down to <= 3 WITHOUT splitting atomic tool block!
    stm.append(Message(role="assistant", content="a2"))
    ctx3, total3, trimmed3, trimmed_now3 = stm.build_context()
    assert total3 == 7
    assert trimmed_now3 is True
    assert trimmed3 >= 4
    # No orphaned tool messages at start of context
    assert ctx3[0].role != "tool"
    assert [m.content for m in ctx3] == ["a1", "u2", "a2"]

    # State round-trip
    saved_state = stm.export_state()
    stm_reloaded = ShortTermMemory()
    stm_reloaded.load_state(saved_state, messages=stm.messages)
    ctx4, _, trimmed4, _ = stm_reloaded.build_context()
    assert trimmed4 == trimmed3
    assert [m.content for m in ctx4] == ["a1", "u2", "a2"]


def test_working_and_long_term_memory(tmp_path):
    ltm = JsonLongTermMemory(tmp_path / "memory", namespace="user_1")
    ltm.add("用户偏好简洁中文回答", category="preference", tags=["中文", "风格"], importance=5)
    ltm.add("Python 3.13 project uses pytest", category="project", tags=["python", "test"], importance=3)

    # Re-instantiate from disk
    ltm2 = JsonLongTermMemory(tmp_path / "memory", namespace="user_1")
    hits_zh = ltm2.search("中文回答偏好")
    assert len(hits_zh) >= 1
    assert "简洁中文" in hits_zh[0].content

    hits_en = ltm2.search("pytest")
    assert len(hits_en) == 1
    assert "Python 3.13" in hits_en[0].content

    mm = MemoryManager(
        short_term=ShortTermMemory(),
        long_term=ltm2,
        persist_tool_steps=False,
    )
    mm.begin_run("请用中文回答")
    mm.working.set("plan", "step1")
    mm.working.append_message(
        Message(role="assistant", content="", tool_calls=[ToolCall(id="c1", name="t", raw_arguments="{}")])
    )
    mm.working.append_message(Message(role="tool", tool_call_id="c1", name="t", content="huge intermediate"))
    msgs, trace = mm.build_llm_messages("You are helpful.")
    assert trace.working_scratchpad_keys == ["plan"]
    assert len(trace.long_term_recalled) >= 1
    assert msgs[0].role == "system"

    # persist_tool_steps=False drops intermediate tool calls from short-term memory
    mm.commit_run("好的，明白。")
    assert len(mm.working.messages) == 0
    assert [m.role for m in mm.short_term.messages] == ["user", "assistant"]
    assert mm.short_term.messages[1].content == "好的，明白。"
