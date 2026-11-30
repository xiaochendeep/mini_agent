from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class PersonalizationConfig(BaseModel):
    """User-customizable assistant tone, style, and formatting preferences."""

    base_style: Literal["default", "professional", "friendly", "concise", "tutor"] = "default"
    warmth: Literal["default", "more", "less"] = "default"
    enthusiasm: Literal["default", "more", "less"] = "default"
    emoji: Literal["default", "more", "less", "none"] = "default"
    visual_answers: Literal["default", "more_visual", "text_only"] = "default"
    headers_and_lists: Literal["default", "structured", "prose"] = "default"
    custom_instructions: str = ""


_BASE_STYLE_MAP = {
    "professional": "Use a clear, objective, and professional tone.",
    "friendly": "Use a relaxed, approachable, and conversational tone.",
    "concise": "Be concise and direct; lead with the answer without filler.",
    "tutor": "Explain concepts step by step like a patient mentor.",
}

_WARMTH_MAP = {
    "more": "Sound warm, empathetic, and encouraging.",
    "less": "Keep phrasing matter-of-fact and neutral with minimal pleasantries.",
}

_ENTHUSIASM_MAP = {
    "more": "Bring upbeat energy and positive momentum to replies.",
    "less": "Keep energy calm, restrained, and understated.",
}

_EMOJI_MAP = {
    "more": "Use relevant emojis naturally to highlight key points.",
    "less": "Use emojis sparingly (at most one or two when helpful).",
    "none": "Do not use any emojis in replies.",
}

_VISUAL_MAP = {
    "more_visual": "Prefer structured Markdown tables, ASCII/Mermaid diagrams, and visual summaries whenever helpful.",
    "text_only": "Prefer clean plain prose without decorative formatting or diagrams.",
}

_HEADERS_MAP = {
    "structured": "Organize longer replies clearly with headings and bulleted lists.",
    "prose": "Prefer cohesive paragraphs over heavy headings or bullet lists.",
}


def compile_persona_prompt(base_system_prompt: str, cfg: PersonalizationConfig | None) -> str:
    """Compile personalization choices into a deterministic static system prompt suffix (cache-friendly)."""
    base = (base_system_prompt or "").strip()
    if cfg is None:
        return base

    directives: list[str] = []
    if cfg.base_style in _BASE_STYLE_MAP:
        directives.append(_BASE_STYLE_MAP[cfg.base_style])
    if cfg.warmth in _WARMTH_MAP:
        directives.append(_WARMTH_MAP[cfg.warmth])
    if cfg.enthusiasm in _ENTHUSIASM_MAP:
        directives.append(_ENTHUSIASM_MAP[cfg.enthusiasm])
    if cfg.emoji in _EMOJI_MAP:
        directives.append(_EMOJI_MAP[cfg.emoji])
    if cfg.visual_answers in _VISUAL_MAP:
        directives.append(_VISUAL_MAP[cfg.visual_answers])
    if cfg.headers_and_lists in _HEADERS_MAP:
        directives.append(_HEADERS_MAP[cfg.headers_and_lists])
    if cfg.custom_instructions.strip():
        directives.append(f"Custom user instructions: {cfg.custom_instructions.strip()}")

    if not directives:
        return base

    persona_block = "[Response Style & Personalization]\n" + "\n".join(f"- {d}" for d in directives)
    return f"{base}\n\n{persona_block}" if base else persona_block
