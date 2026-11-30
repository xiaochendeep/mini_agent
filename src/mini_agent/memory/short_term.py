from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from ..types import CompactionRecord, Message

if TYPE_CHECKING:
    from ..llm.base import LLMProvider


def _message_chars(msg: Message) -> int:
    total = len(msg.content or "")
    for tc in msg.tool_calls:
        total += len(tc.name) + len(tc.raw_arguments)
    return total


def estimate_text_tokens(text: str) -> int:
    """Fast heuristic token estimator supporting both CJK and ASCII text."""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, int(cjk * 1.4 + other / 3.5))


def estimate_messages_tokens(messages: list[Message]) -> int:
    """Estimate total prompt tokens across a list of messages."""
    total = 0
    for msg in messages:
        total += 6 + estimate_text_tokens(msg.content or "")
        for tc in msg.tool_calls:
            total += 8 + estimate_text_tokens(tc.name) + estimate_text_tokens(tc.raw_arguments)
    return total


class ShortTermMemory:
    """Session-scoped conversation memory with atomic tool-call grouping and cache-friendly watermark trimming."""

    def __init__(
        self,
        high_watermark_messages: int | None = 40,
        low_watermark_messages: int | None = 24,
        high_watermark_chars: int | None = None,
        low_watermark_chars: int | None = None,
    ) -> None:
        if (
            high_watermark_messages is not None
            and low_watermark_messages is not None
            and low_watermark_messages > high_watermark_messages
        ):
            raise ValueError("low_watermark_messages cannot exceed high_watermark_messages")
        if (
            high_watermark_chars is not None
            and low_watermark_chars is not None
            and low_watermark_chars > high_watermark_chars
        ):
            raise ValueError("low_watermark_chars cannot exceed high_watermark_chars")

        self.high_watermark_messages = high_watermark_messages
        self.low_watermark_messages = low_watermark_messages
        self.high_watermark_chars = high_watermark_chars
        self.low_watermark_chars = low_watermark_chars
        self.messages: list[Message] = []
        self.context_start_index: int = 0
        self.context_summary: str = ""

    def append(self, message: Message) -> None:
        self.messages.append(message)

    def extend(self, messages: list[Message]) -> None:
        self.messages.extend(messages)

    @staticmethod
    def _group_atomic_blocks(messages: list[Message]) -> list[list[Message]]:
        """Group assistant(tool_calls) with all immediately following tool messages into indivisible blocks."""
        blocks: list[list[Message]] = []
        i = 0
        n = len(messages)
        while i < n:
            msg = messages[i]
            if msg.role == "assistant" and msg.tool_calls:
                block = [msg]
                j = i + 1
                while j < n and messages[j].role == "tool":
                    block.append(messages[j])
                    j += 1
                blocks.append(block)
                i = j
            else:
                blocks.append([msg])
                i += 1
        return blocks

    def _exceeds_high_watermark(self, active: list[Message]) -> bool:
        if self.high_watermark_messages is not None and len(active) > self.high_watermark_messages:
            return True
        if self.high_watermark_chars is not None:
            total_chars = sum(_message_chars(m) for m in active)
            if total_chars > self.high_watermark_chars:
                return True
        return False

    def _exceeds_low_watermark(self, msg_count: int, char_count: int) -> bool:
        if self.low_watermark_messages is not None and msg_count > self.low_watermark_messages:
            return True
        if self.low_watermark_chars is not None and char_count > self.low_watermark_chars:
            return True
        return False

    def build_context(self) -> tuple[list[Message], int, int, bool]:
        """Return (active_messages, total_messages, trimmed_count, watermark_trimmed_now)."""
        total = len(self.messages)
        if self.context_start_index > total:
            self.context_start_index = total

        active = self.messages[self.context_start_index :]
        if not active or not self._exceeds_high_watermark(active):
            return list(active), total, self.context_start_index, False

        blocks = self._group_atomic_blocks(active)
        cur_msgs = len(active)
        cur_chars = sum(_message_chars(m) for m in active)
        dropped_msgs = 0
        start_block_idx = 0

        # Always retain at least the newest atomic block
        while start_block_idx < len(blocks) - 1 and self._exceeds_low_watermark(cur_msgs, cur_chars):
            blk = blocks[start_block_idx]
            blk_len = len(blk)
            blk_chars = sum(_message_chars(m) for m in blk)
            cur_msgs -= blk_len
            cur_chars -= blk_chars
            dropped_msgs += blk_len
            start_block_idx += 1

        self.context_start_index += dropped_msgs
        remaining = self.messages[self.context_start_index :]
        return list(remaining), total, self.context_start_index, dropped_msgs > 0

    async def compact_if_needed(
        self,
        provider: LLMProvider | None,
        system_prompt: str,
        working_messages: list[Message],
        context_window: int,
        threshold_ratio: float = 0.80,
        keep_recent_ratio: float = 0.30,
        mode: Literal["summarize", "watermark_trim"] = "summarize",
        last_known_input_tokens: int | None = None,
    ) -> CompactionRecord | None:
        """Compact older atomic blocks when context usage reaches threshold_ratio (default 80%)."""
        if context_window <= 0 or threshold_ratio <= 0:
            return None

        active = self.messages[self.context_start_index :]
        if not active:
            return None

        probe_msgs: list[Message] = []
        if system_prompt.strip():
            probe_msgs.append(Message(role="system", content=system_prompt))
        if self.context_summary:
            probe_msgs.append(Message(role="system", content=self.context_summary))
        probe_msgs.extend(active)
        probe_msgs.extend(working_messages)

        estimated_before = estimate_messages_tokens(probe_msgs)
        tokens_before = max(estimated_before, last_known_input_tokens or 0)
        limit_tokens = int(context_window * threshold_ratio)
        if tokens_before < limit_tokens:
            return None

        blocks = self._group_atomic_blocks(active)
        if len(blocks) <= 1:
            return None

        keep_budget = max(1, int(context_window * keep_recent_ratio))
        kept_tokens = 0
        cut_block_idx = len(blocks) - 1
        # Keep newest blocks up to keep_budget (always keeping at least the newest block)
        for idx in range(len(blocks) - 1, 0, -1):
            blk_tok = estimate_messages_tokens(blocks[idx])
            if idx < len(blocks) - 1 and kept_tokens + blk_tok > keep_budget:
                break
            kept_tokens += blk_tok
            cut_block_idx = idx

        if cut_block_idx <= 0:
            cut_block_idx = 1

        dropped_blocks = blocks[:cut_block_idx]
        kept_blocks = blocks[cut_block_idx:]
        dropped_msgs = [m for blk in dropped_blocks for m in blk]
        kept_msgs = [m for blk in kept_blocks for m in blk]

        new_summary = ""
        if mode == "summarize":
            lines: list[str] = []
            if self.context_summary:
                lines.append(f"[Previous Summary]\n{self.context_summary}")
            for m in dropped_msgs:
                snippet = (m.content or "").strip()
                if len(snippet) > 400:
                    snippet = snippet[:400] + "..."
                if m.tool_calls:
                    tc_names = ", ".join(tc.name for tc in m.tool_calls)
                    snippet = f"{snippet} [tool_calls: {tc_names}]".strip()
                lines.append(f"{m.role}: {snippet}")
            transcript = "\n".join(lines[-80:])

            if provider is not None:
                try:
                    from ..llm.base import LLMParams

                    resp = await provider.generate(
                        messages=[
                            Message(
                                role="system",
                                content=(
                                    "Compress the earlier conversation history into a concise, "
                                    "factual <context_summary> preserving user goals, key decisions, "
                                    "file paths, code symbols, and unfinished tasks."
                                ),
                            ),
                            Message(role="user", content=transcript),
                        ],
                        tools=None,
                        params=LLMParams(temperature=0.0, max_tokens=600),
                    )
                    if resp.content.strip():
                        new_summary = f"<context_summary>\n{resp.content.strip()}\n</context_summary>"
                except Exception:
                    new_summary = ""

            if not new_summary:
                # Deterministic fallback summary
                bullets = [ln for ln in lines[:12]]
                new_summary = "<context_summary>\n" + "\n".join(bullets) + "\n</context_summary>"

            self.context_summary = new_summary

        self.context_start_index += len(dropped_msgs)

        after_msgs: list[Message] = []
        if system_prompt.strip():
            after_msgs.append(Message(role="system", content=system_prompt))
        if self.context_summary:
            after_msgs.append(Message(role="system", content=self.context_summary))
        after_msgs.extend(kept_msgs)
        after_msgs.extend(working_messages)
        tokens_after = estimate_messages_tokens(after_msgs)

        return CompactionRecord(
            trigger_reason=f"reached_{int(threshold_ratio * 100)}_percent",
            context_window=context_window,
            threshold_ratio=threshold_ratio,
            tokens_before=tokens_before,
            tokens_after=tokens_after,
            summarized_message_count=len(dropped_msgs),
            kept_message_count=len(kept_msgs),
            summary_text=self.context_summary,
            mode=mode,
        )

    def export_state(self) -> dict[str, Any]:
        return {
            "context_start_index": self.context_start_index,
            "context_summary": self.context_summary,
            "high_watermark_messages": self.high_watermark_messages,
            "low_watermark_messages": self.low_watermark_messages,
            "high_watermark_chars": self.high_watermark_chars,
            "low_watermark_chars": self.low_watermark_chars,
        }

    def load_state(self, state: dict[str, Any], messages: list[Message] | None = None) -> None:
        if messages is not None:
            self.messages = list(messages)
        self.context_start_index = int(state.get("context_start_index") or 0)
        self.context_summary = str(state.get("context_summary") or "")
        if self.context_start_index < 0:
            self.context_start_index = 0
        if self.context_start_index > len(self.messages):
            self.context_start_index = len(self.messages)
