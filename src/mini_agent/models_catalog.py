from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

CacheStrategy = Literal["implicit_prefix", "explicit_breakpoints", "none"]


class ModelProfile(BaseModel):
    """Capabilities and automatic cache strategy for a model family."""

    pattern: str
    display_name: str
    provider_family: str
    context_window: int
    cache_strategy: CacheStrategy = "implicit_prefix"
    notes: str = ""


_BUILTIN_PROFILES: list[ModelProfile] = [
    ModelProfile(
        pattern="gemini-demo-mock",
        display_name="Mini Agent Mock",
        provider_family="mock",
        context_window=128_000,
        cache_strategy="implicit_prefix",
        notes="Local offline demo provider simulating prefix caching & reasoning tokens.",
    ),
    ModelProfile(
        pattern="claude-",
        display_name="Claude (Anthropic)",
        provider_family="anthropic",
        context_window=200_000,
        cache_strategy="explicit_breakpoints",
        notes="Injects explicit cache_control breakpoints on system and stable prefix messages.",
    ),
    ModelProfile(
        pattern="deepseek-",
        display_name="DeepSeek",
        provider_family="deepseek",
        context_window=64_000,
        cache_strategy="implicit_prefix",
        notes="Automatic prefix caching tracked via prompt_cache_hit_tokens / miss_tokens.",
    ),
    ModelProfile(
        pattern="gpt-4o",
        display_name="GPT-4o",
        provider_family="openai",
        context_window=128_000,
        cache_strategy="implicit_prefix",
        notes="Automatic OpenAI prefix caching (>=1024 tokens) via cached_tokens.",
    ),
    ModelProfile(
        pattern="gpt-4.1",
        display_name="GPT-4.1",
        provider_family="openai",
        context_window=1_000_000,
        cache_strategy="implicit_prefix",
        notes="Large-window OpenAI model with automatic prefix caching.",
    ),
    ModelProfile(
        pattern="gpt-5",
        display_name="GPT-5",
        provider_family="openai",
        context_window=200_000,
        cache_strategy="implicit_prefix",
        notes="Automatic OpenAI prefix caching.",
    ),
    ModelProfile(
        pattern="o1",
        display_name="OpenAI o1/o3/o4",
        provider_family="openai",
        context_window=200_000,
        cache_strategy="implicit_prefix",
        notes="Reasoning model family with reasoning_tokens tracking.",
    ),
    ModelProfile(
        pattern="o3",
        display_name="OpenAI o3",
        provider_family="openai",
        context_window=200_000,
        cache_strategy="implicit_prefix",
        notes="Reasoning model family with reasoning_tokens tracking.",
    ),
    ModelProfile(
        pattern="o4",
        display_name="OpenAI o4",
        provider_family="openai",
        context_window=200_000,
        cache_strategy="implicit_prefix",
        notes="Reasoning model family with reasoning_tokens tracking.",
    ),
    ModelProfile(
        pattern="gemini-",
        display_name="Google Gemini",
        provider_family="google",
        context_window=1_000_000,
        cache_strategy="implicit_prefix",
        notes="1M context window with implicit prefix caching.",
    ),
    ModelProfile(
        pattern="qwen",
        display_name="Alibaba Qwen",
        provider_family="qwen",
        context_window=128_000,
        cache_strategy="implicit_prefix",
        notes="Automatic prefix caching on compatible endpoints.",
    ),
]


def list_builtin_profiles() -> list[ModelProfile]:
    """Return all built-in model capability profiles."""
    return [p.model_copy() for p in _BUILTIN_PROFILES]


def resolve_model_profile(
    model_name: str,
    custom_context_window: int | None = None,
    custom_cache_strategy: CacheStrategy | None = None,
) -> ModelProfile:
    """Resolve context window and cache strategy for a model name with optional user overrides."""
    normalized = (model_name or "").strip().lower()
    matched: ModelProfile | None = None

    for profile in _BUILTIN_PROFILES:
        pat = profile.pattern.lower()
        if normalized == pat or normalized.startswith(pat) or pat in normalized:
            matched = profile.model_copy()
            break

    if matched is None:
        matched = ModelProfile(
            pattern=model_name or "custom",
            display_name=model_name or "Custom Model",
            provider_family="openai_compatible",
            context_window=128_000,
            cache_strategy="implicit_prefix",
            notes="Default profile for OpenAI-compatible models.",
        )

    if custom_context_window and custom_context_window > 0:
        matched.context_window = custom_context_window
    if custom_cache_strategy is not None:
        matched.cache_strategy = custom_cache_strategy

    return matched
