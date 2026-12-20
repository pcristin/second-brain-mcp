from __future__ import annotations

import math
from typing import Any


def _nearest_rank(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(percentile * len(ordered)))
    return round(ordered[rank - 1], 3)


def _distribution(values: list[float]) -> dict[str, Any]:
    return {
        "sample_count": len(values),
        "p50_ms": _nearest_rank(values, 0.50),
        "p95_ms": _nearest_rank(values, 0.95),
        "p99_ms": _nearest_rank(values, 0.99),
        "max_ms": round(max(values), 3) if values else None,
    }


def _acceptance(
    mode: str,
    provider: str,
    stage_samples: dict[str, list[float]],
    *,
    degraded_sample_count: int = 0,
    sample_count: int | None = None,
    requested_sample_count: int | None = None,
    successful_sample_count: int | None = None,
    sample_error_count: int = 0,
    scenario_error_count: int = 0,
) -> tuple[bool | None, dict[str, Any]]:
    thresholds: dict[str, Any] = {
        "fast": {
            "total_p95_ms_max": 1000,
            "total_p99_ms_max": 2000,
            "degraded_samples_max": 0,
            "sample_errors_max": 0,
            "scenario_errors_max": 0,
        },
        "balanced_real": {
            "total_p95_ms_max": 5000,
            "degradation_rate_max": 0.05,
        },
        "cold_index_population": "reported separately; no additional target was supplied",
    }
    if mode == "fast":
        totals = stage_samples.get("total", [])
        p95 = _nearest_rank(totals, 0.95)
        p99 = _nearest_rank(totals, 0.99)
        requested = (
            requested_sample_count
            if requested_sample_count is not None
            else sample_count if sample_count is not None else len(totals)
        )
        observed = sample_count if sample_count is not None else len(totals)
        successful = (
            successful_sample_count
            if successful_sample_count is not None
            else observed - sample_error_count
        )
        thresholds["fast"]["required_successful_samples"] = requested
        passed = (
            requested > 0
            and successful == requested
            and degraded_sample_count == 0
            and sample_error_count == 0
            and scenario_error_count == 0
            and p95 is not None
            and p95 <= 1000
            and p99 is not None
            and p99 <= 2000
        )
        return passed, thresholds
    if provider != "real":
        return None, thresholds
    totals = stage_samples.get("total", [])
    count = len(totals) if sample_count is None else sample_count
    degradation_rate = degraded_sample_count / count if count > 0 else math.inf
    p95 = _nearest_rank(totals, 0.95)
    return (
        bool(totals)
        and count > 0
        and p95 is not None
        and p95 <= 5000
        and degradation_rate <= 0.05,
        thresholds,
    )
