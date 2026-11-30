from __future__ import annotations

import json
from typing import Any

from ..types import MemoryTrace, Message
from .long_term import LongTermMemory
from .short_term import ShortTermMemory
from .working import WorkingMemory


class MemoryManager:
    """Coordinates Working (per-run), Short-Term (per-session), and Long-Term (cross-session) memory."""

    def __init__(
        self,
        working: WorkingMemory | None = None,
        short_term: ShortTermMemory | None = None,
        long_term: LongTermMemory | None = None,
        persist_tool_steps: bool = True,
        auto_recall_long_term: bool = True,
        long_term_recall_limit: int = 5,
    ) -> None:
        self.working = working or WorkingMemory()
        self.short_term = short_term or ShortTermMemory()
        self.long_term = long_term
        self.persist_tool_steps = persist_tool_steps
        self.auto_recall_long_term = auto_recall_long_term
        self.long_term_recall_limit = long_term_recall_limit

    def begin_run(self, user_input: str) -> None:
        """Reset working memory for a new run, optionally recall long-term memories, and record user input."""
        self.working.clear()
        if self.long_term is not None and self.auto_recall_long_term:
            self.working.recalled_long_term = self.long_term.search(
                query=user_input,
                limit=self.long_term_recall_limit,
            )
        self.working.append_message(Message(role="user", content=user_input))

    def _format_run_context_message(self) -> Message | None:
        sections: list[str] = []
        if self.working.recalled_long_term:
            lines = [
                f"- [{item.category}] {item.content}"
                for item in self.working.recalled_long_term
            ]
            sections.append("Recalled Long-Term Memory:\n" + "\n".join(lines))

        if self.working.scratchpad:
            scratch_json = json.dumps(self.working.scratchpad, ensure_ascii=False)
            sections.append(f"Working Scratchpad:\n{scratch_json}")

        if not sections:
            return None

        return Message(
            role="system",
            content="\n\n".join(sections),
        )

    def build_llm_messages(self, system_prompt: str) -> tuple[list[Message], MemoryTrace]:
        """Assemble messages in cache-friendly order (static system -> stable short-term -> run context -> working)."""
        assembled: list[Message] = []
        if system_prompt.strip():
            assembled.append(Message(role="system", content=system_prompt))

        if self.short_term.context_summary:
            assembled.append(Message(role="system", content=self.short_term.context_summary))

        short_active, total_hist, trimmed_count, trimmed_now = self.short_term.build_context()
        assembled.extend(short_active)

        run_ctx_msg = self._format_run_context_message()
        if run_ctx_msg is not None:
            assembled.append(run_ctx_msg)

        assembled.extend(self.working.messages)

        trace = MemoryTrace(
            short_term_total_messages=total_hist,
            short_term_included_messages=len(short_active),
            short_term_trimmed_messages=trimmed_count,
            watermark_trimmed=trimmed_now,
            working_messages_count=len(self.working.messages),
            working_scratchpad_keys=self.working.keys(),
            long_term_recalled=[
                {
                    "id": item.id,
                    "category": item.category,
                    "content": item.content,
                }
                for item in self.working.recalled_long_term
            ],
        )
        return assembled, trace

    def commit_run(self, final_answer: str) -> None:
        """Promote completed run messages into short-term memory according to persist_tool_steps."""
        if not self.working.messages:
            return

        if self.persist_tool_steps:
            to_commit = list(self.working.messages)
            # Ensure final assistant message is recorded if run ended via max_steps synthesis
            if not (
                to_commit
                and to_commit[-1].role == "assistant"
                and not to_commit[-1].tool_calls
                and to_commit[-1].content == final_answer
            ):
                if final_answer and (not to_commit or to_commit[-1].role != "assistant" or to_commit[-1].tool_calls):
                    to_commit.append(Message(role="assistant", content=final_answer))
            self.short_term.extend(to_commit)
        else:
            user_msg = next((m for m in self.working.messages if m.role == "user"), None)
            if user_msg is not None:
                self.short_term.append(user_msg)
            self.short_term.append(Message(role="assistant", content=final_answer))

        self.working.clear()
