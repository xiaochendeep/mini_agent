from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Literal

from .session.store import SessionStore
from .types import StepRecord, Usage


def _parse_iso_local(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            return dt.astimezone().replace(tzinfo=None)
        return dt
    except Exception:
        return None


def _iter_steps(steps: list[StepRecord]):
    for step in steps:
        yield step, False
        for ex in step.tool_executions:
            if ex.subagent_trace is not None:
                for sub_step, _ in _iter_steps(ex.subagent_trace.steps):
                    yield sub_step, True


def compute_usage_analytics(
    store: SessionStore,
    granularity: Literal["hour", "day"] = "hour",
    window: int | None = None,
    hourly_limit: int | None = None,
    daily_limit: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Aggregate token, cache, and step metrics by hour (24h) or day (7d/30d) across all sessions."""
    ref_now = (now or datetime.now()).replace(minute=0, second=0, microsecond=0)
    if window is None:
        window = 24 if granularity == "hour" else 7
    window = max(1, min(90, window))

    bucket_keys: list[str] = []
    bucket_labels: dict[str, str] = {}
    if granularity == "hour":
        for offset in range(window - 1, -1, -1):
            dt = ref_now - timedelta(hours=offset)
            key = dt.strftime("%Y-%m-%d %H")
            bucket_keys.append(key)
            bucket_labels[key] = dt.strftime("%H:00")
    else:
        today = ref_now.replace(hour=0)
        for offset in range(window - 1, -1, -1):
            dt = today - timedelta(days=offset)
            key = dt.strftime("%Y-%m-%d")
            bucket_keys.append(key)
            bucket_labels[key] = dt.strftime("%m-%d")

    buckets: dict[str, dict[str, Any]] = {
        k: {
            "key": k,
            "label": bucket_labels[k],
            "input_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "uncached_input_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "total_tokens": 0,
            "steps": 0,
        }
        for k in bucket_keys
    }

    total_usage = Usage()
    main_tokens = 0
    subagent_tokens = 0
    total_steps = 0
    total_runs = 0
    by_model: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"model": "", "total_tokens": 0, "cache_read_tokens": 0, "steps": 0}
    )

    cur_hour_key = ref_now.strftime("%Y-%m-%d %H")
    cur_day_key = ref_now.strftime("%Y-%m-%d")
    cur_hour_tokens = 0
    cur_day_tokens = 0

    sessions = store.list_sessions()
    for sess in sessions:
        total_runs += len(sess.runs)
        for run in sess.runs:
            for step, is_sub in _iter_steps(run.steps):
                u = step.llm_response.usage
                dt = _parse_iso_local(step.started_at)
                if dt is not None:
                    h_key = dt.strftime("%Y-%m-%d %H")
                    d_key = dt.strftime("%Y-%m-%d")
                    if h_key == cur_hour_key:
                        cur_hour_tokens += u.total_tokens
                    if d_key == cur_day_key:
                        cur_day_tokens += u.total_tokens

                    target_key = h_key if granularity == "hour" else d_key
                    if target_key in buckets:
                        b = buckets[target_key]
                        b["input_tokens"] += u.input_tokens
                        b["cache_read_tokens"] += u.cache_read_tokens
                        b["cache_write_tokens"] += u.cache_write_tokens
                        b["uncached_input_tokens"] += u.uncached_input_tokens
                        b["output_tokens"] += u.output_tokens
                        b["reasoning_tokens"] += u.reasoning_tokens
                        b["total_tokens"] += u.total_tokens
                        b["steps"] += 1

                total_usage = total_usage + u
                total_steps += 1
                if is_sub:
                    subagent_tokens += u.total_tokens
                else:
                    main_tokens += u.total_tokens

                model_name = step.llm_response.model or sess.model or "unknown"
                m = by_model[model_name]
                m["model"] = model_name
                m["total_tokens"] += u.total_tokens
                m["cache_read_tokens"] += u.cache_read_tokens
                m["steps"] += 1

    cache_hit_rate = (
        round((total_usage.cache_read_tokens / total_usage.input_tokens) * 100, 1)
        if total_usage.input_tokens > 0
        else 0.0
    )

    return {
        "granularity": granularity,
        "window": window,
        "totals": {
            "total_sessions": len(sessions),
            "total_runs": total_runs,
            "total_steps": total_steps,
            "main_tokens": main_tokens,
            "subagent_tokens": subagent_tokens,
            "cache_hit_rate": cache_hit_rate,
            "usage": total_usage.model_dump(),
        },
        "buckets": [buckets[k] for k in bucket_keys],
        "by_model": sorted(by_model.values(), key=lambda x: x["total_tokens"], reverse=True),
        "budget": {
            "current_hour_tokens": cur_hour_tokens,
            "hourly_limit": hourly_limit,
            "hourly_exceeded": bool(hourly_limit and cur_hour_tokens > hourly_limit),
            "current_day_tokens": cur_day_tokens,
            "daily_limit": daily_limit,
            "daily_exceeded": bool(daily_limit and cur_day_tokens > daily_limit),
        },
    }
