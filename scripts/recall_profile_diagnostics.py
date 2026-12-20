"""Private, text-free per-sample diagnostics for recall profiles."""

from __future__ import annotations

import math
from typing import Any


_CACHE_STATES = {"hit", "miss", "error", "timeout", "busy", "disabled"}
_RERANK_OUTCOMES = {
    "succeeded": "success",
    "timeout": "timeout",
    "degraded": "failure",
    "partial": "partial",
    "partial_recovered": "success",
    "skipped": "not_attempted",
    "not_attempted": "not_attempted",
}
_LIMITING_BUDGETS = {"hard_deadline", "target_latency", "stage_cap", "none"}


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(float(value)):
        return None
    return max(0, value)


def _first(events: list[dict[str, Any]], name: str) -> dict[str, Any]:
    return next((event for event in events if event.get("event") == name), {})


def sample_diagnostics(
    result: dict[str, Any],
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    timings = result.get("stage_timings_ms")
    if not isinstance(timings, dict):
        timings = {}
    phase = _first(events, "balanced_phase")
    plan = _first(events, "rerank_plan")
    payload = _first(events, "rerank_payload")
    semantic = _first(events, "semantic_scan")
    calls = []
    for event in events:
        if event.get("event") != "provider_call":
            continue
        calls.append({
            key: event[key]
            for key in (
                "kind",
                "admission_wait_ms",
                "operation_wait_ms",
                "outcome",
            )
            if key in event
        })
    local_steps: dict[str, float] = {}
    for event in events:
        if event.get("event") == "local_step" and isinstance(event.get("step"), str):
            value = _number(event.get("duration_ms"))
            if value is not None:
                step = event["step"]
                local_steps[step] = round(local_steps.get(step, 0.0) + value, 3)
    status = str(result.get("rerank_status", ""))
    failure = str(result.get("rerank_failure_code", ""))
    rerank_outcome = (
        "provider_busy"
        if failure == "provider_busy"
        else "timeout"
        if failure == "deadline_exhausted"
        else _RERANK_OUTCOMES.get(status, "failure")
    )
    cache_status = str(result.get("cache_status", ""))
    attempts = result.get("rerank_attempts")
    attempts = attempts if isinstance(attempts, int) and not isinstance(attempts, bool) else None
    return {
        "local_steps_ms": local_steps,
        "local_worker_ms": _number(timings.get("local")),
        "pre_ranking_critical_path_ms": _number(phase.get("duration_ms")),
        "elapsed_before_rerank_ms": _number(plan.get("elapsed_before_rerank_ms")),
        "planned_timeout_ms": _number(plan.get("timeout_ms")),
        "limiting_budget": (
            plan.get("limiting_budget")
            if plan.get("limiting_budget") in _LIMITING_BUDGETS
            else None
        ),
        "candidate_count": _number(plan.get("candidate_count")),
        "payload_bytes": _number(payload.get("payload_bytes")),
        "provider_calls": calls,
        "rerank_attempts": attempts,
        "rerank_outcome": rerank_outcome,
        "cache_status": cache_status if cache_status in _CACHE_STATES else "unknown",
        "semantic_row_count": _number(semantic.get("row_count")),
    }
