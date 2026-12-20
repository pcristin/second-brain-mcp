"""Bounded, current-release metric views used by the historical metrics API."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from typing import Any


def current_release_timestamp(
    record: dict[str, Any],
    release_id: str,
    window_start: datetime,
    evaluated_at: datetime,
) -> datetime | None:
    if record.get("release_id") != release_id:
        return None
    raw = record.get("ts") or record.get("timestamp_utc")
    try:
        timestamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if timestamp.tzinfo is None:
        return None
    timestamp = timestamp.astimezone(timezone.utc)
    if timestamp < window_start or timestamp > evaluated_at:
        return None
    return timestamp


def accumulate_capture_outcome(capture: dict[str, Any], record: dict[str, Any]) -> None:
    """Classify an attempted capture by durability, independently of verification."""
    outcome = str(record.get("outcome") or "").strip()
    if not outcome:
        outcome = "system_failure" if record.get("ok") is False else "unknown"
    elif outcome in {"recorded_unverified", "routed_review"}:
        reasons = str(record.get("degraded_reasons") or "").replace(",", "|").split("|")
        if "source_not_committed" in reasons:
            outcome = "retained_uncommitted"
    capture["total"] += 1
    _increment(capture["by_outcome"], outcome)


def build_current_release_summary(
    release_id: str,
    tool_samples: dict[str, deque[tuple[dict[str, Any], datetime]]],
    mode_samples: dict[str, deque[tuple[dict[str, Any], datetime]]],
    window_start: datetime,
    evaluated_at: datetime,
) -> dict[str, Any]:
    by_tool = {
        tool: _latency_summary(samples)
        for tool, samples in sorted(tool_samples.items())
    }
    by_mode = {
        mode: _latency_summary(samples)
        for mode, samples in sorted(mode_samples.items())
    }
    capture = {"total": 0, "by_outcome": {}}
    connectors = {
        "total": 0,
        "by_outcome": {},
        "by_connector": {},
        "by_reason": {},
    }
    degradations = {"total": 0, "by_mode": {}, "by_reason": {}}
    query_cache: dict[str, int] = {}
    reranker: dict[str, int] = {}
    stages: dict[str, dict[str, list[tuple[dict[str, Any], datetime]]]] = {}

    for record, _timestamp in tool_samples.get("capture_memory", ()):
        accumulate_capture_outcome(capture, record)
    for record, _timestamp in tool_samples.get("ingest_connector_event", ()):
        outcome = str(record.get("outcome") or "").strip()
        if not outcome:
            continue
        connectors["total"] += 1
        _increment(connectors["by_outcome"], outcome)
        connector = str(record.get("connector") or "").strip()
        reason = str(record.get("quarantine_reason") or "").strip()
        if connector:
            _increment(connectors["by_connector"], connector)
        if reason:
            _increment(connectors["by_reason"], reason)

    for mode, samples in mode_samples.items():
        mode_stages: dict[str, list[tuple[dict[str, Any], datetime]]] = {}
        for record, timestamp in samples:
            for key, value in record.items():
                if (
                    key.startswith("stage_")
                    and key.endswith("_ms")
                    and isinstance(value, (int, float))
                    and not isinstance(value, bool)
                ):
                    stage = key[len("stage_") : -3]
                    mode_stages.setdefault(stage, []).append(
                        ({"duration_ms": max(0, int(value))}, timestamp)
                    )
            cache = str(record.get("cache_status") or "").strip()
            rerank = str(record.get("rerank_status") or "").strip()
            if cache:
                _increment(query_cache, cache)
            if rerank:
                _increment(reranker, rerank)
            if bool(record.get("degraded")):
                degradations["total"] += 1
                _increment(degradations["by_mode"], mode)
                raw = str(record.get("degraded_reasons") or "")
                for reason in {
                    value.strip()
                    for value in raw.replace(",", "|").split("|")
                    if value.strip()
                }:
                    _increment(degradations["by_reason"], reason)
        if mode_stages:
            stages[mode] = mode_stages

    by_stage = {
        mode: {
            stage: _latency_summary(samples)
            for stage, samples in sorted(mode_stages.items())
        }
        for mode, mode_stages in sorted(stages.items())
    }
    all_samples = [sample for values in tool_samples.values() for sample in values]
    all_times = [timestamp for _record, timestamp in all_samples]
    sample_count = len(all_samples)
    latency = {
        "window_size": 1000,
        "by_tool": by_tool,
        "recall_by_mode": by_mode,
        "recall_stages_by_mode": by_stage,
    }
    result = {
        "release_id": release_id,
        "window_seconds": 86400,
        "sample_count": sample_count,
        "sample_window": {
            "start_utc": _iso(window_start),
            "end_utc": _iso(evaluated_at),
        },
        "earliest_utc": _iso(min(all_times)) if all_times else None,
        "latest_utc": _iso(max(all_times)) if all_times else None,
        "latency": latency,
        "capture_outcomes": capture,
        "connector_events": connectors,
        "recall_degradations": degradations,
        "query_cache": query_cache,
        "reranker": reranker,
    }
    return result


def _latency_summary(
    samples: deque[tuple[dict[str, Any], datetime]],
) -> dict[str, Any]:
    values = sorted(max(0, int(record.get("duration_ms") or 0)) for record, _ in samples)
    timestamps = [timestamp for _record, timestamp in samples]
    return {
        "count": len(values),
        "sample_count": len(values),
        "p50_ms": _percentile(values, 0.50),
        "p95_ms": _percentile(values, 0.95),
        "p99_ms": _percentile(values, 0.99),
        "earliest_utc": _iso(min(timestamps)) if timestamps else None,
        "latest_utc": _iso(max(timestamps)) if timestamps else None,
    }


def _percentile(values: list[int], percentile: float) -> int:
    if not values:
        return 0
    index = max(0, min(len(values) - 1, int((len(values) * percentile) + 0.999999) - 1))
    return values[index]


def _iso(timestamp: datetime) -> str:
    return timestamp.astimezone(timezone.utc).isoformat()


def _increment(target: dict[str, int], key: str) -> None:
    target[key] = int(target.get(key, 0)) + 1
