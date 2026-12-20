"""Local append-only operational metrics for the Second Brain MCP service."""

from __future__ import annotations

import json
import math
import os
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .metrics_history import HistoryCheckpoint, MetricHistory, _lines
from .traffic_windows import TrafficWindows

from .slo_policy import (
    METRICS_SCHEMA_VERSION,
    evaluate_metrics,
    load_policy,
)
from .release_identity import current_release_id
from .release_metrics import (
    accumulate_capture_outcome,
    build_current_release_summary,
    current_release_timestamp,
)

METRICS_LOG_REL = ".second-brain-cache/metrics.jsonl"
ROLLING_WINDOW_SIZE = 1000
CURRENT_RELEASE_WINDOW_SECONDS = 86400
RECENT_ERROR_LIMIT = 20
ERROR_DETAIL_FIELDS = frozenset({
    "ts", "event", "tool", "method", "status", "ok", "request_id", "tool_call_id",
    "error_code", "error_type", "failure_stage",
})
PRIVATE_FIELD_NAMES = {
    "answer",
    "arguments",
    "candidates",
    "content",
    "event_id",
    "input",
    "messages",
    "metadata",
    "prompt",
    "query",
    "retrieved_text",
    "source_path",
    "source_uri",
    "text",
    "title",
}


def record_metric(root: Path, event: str, **fields: Any) -> None:
    path = root / METRICS_LOG_REL
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        release = str(fields.pop("release_id", "") or current_release_id(root))
        safe_fields = _safe_fields(fields)
        safe_fields.pop("ts", None)
        safe_fields.pop("event", None)
        record = {
            **safe_fields,
            "ts": datetime.now(timezone.utc).isoformat(),
            "event": str(event),
            "release_id": release,
        }
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        return


def _snapshot_lines(path: Path):
    try:
        handle = path.open("rb")
    except FileNotFoundError:
        return
    with handle:
        # A writer can append while the report is running. Read exactly the
        # prefix visible on open, without retaining the whole journal in RAM.
        for line in _lines(handle, os.fstat(handle.fileno()).st_size):
            yield line.decode("utf-8", errors="replace")


def metrics_status(root: Path, recent_limit: int = 20, *, release_id: str | None = None,
                   checkpoint: HistoryCheckpoint | None = None) -> dict[str, Any]:
    path = root / METRICS_LOG_REL
    from .jev_metrics import empty_summary, accumulate
    status = _empty_status()
    status["jev"] = empty_summary()
    release = release_id or current_release_id(root)
    evaluated_at = datetime.now(timezone.utc)
    window_start = evaluated_at - timedelta(seconds=CURRENT_RELEASE_WINDOW_SECONDS)
    traffic = TrafficWindows(evaluated_at, release, ROLLING_WINDOW_SIZE, checkpoint is not None)
    history = MetricHistory(status, max(1, int(recent_limit)), ROLLING_WINDOW_SIZE, traffic)
    recent_errors: deque[dict[str, Any]] = deque(maxlen=RECENT_ERROR_LIMIT)
    current_tool_samples: dict[str, deque[tuple[dict[str, Any], datetime]]] = defaultdict(
        lambda: deque(maxlen=ROLLING_WINDOW_SIZE)
    )
    current_mode_samples: dict[str, deque[tuple[dict[str, Any], datetime]]] = defaultdict(
        lambda: deque(maxlen=ROLLING_WINDOW_SIZE)
    )
    for record in history.records(path, window_start, checkpoint, _safe_record):
        history.recent.append(record)
        if _recent_failure(record, window_start, evaluated_at):
            recent_errors.append(_safe_record({
                key: value for key, value in record.items() if key in ERROR_DETAIL_FIELDS
            }))
        event = str(record.get("event", ""))
        if event in ("tool_call", "answer_provider"):
            traffic.observe(record)
        if event in {"jev_judgment", "jev_provider"}:
            accumulate(status["jev"], record)
        if event == "http_request":
            _accumulate_http(status["http_requests"], record)
        elif event == "tool_call":
            _accumulate_tool(status["tool_calls"], record)
            _accumulate_operational_tool_metrics(
                status,
                record,
                history.tools,
                history.modes,
                history.stages,
            )
        elif event == "write":
            _accumulate_write(status["writes"], record)
        elif event == "embedding_reindex":
            _accumulate_embedding(status["embedding_reindexes"], record)
        elif event == "eval_run":
            _accumulate_eval(status["eval_runs"], record)
        if event != "tool_call":
            continue
        timestamp = current_release_timestamp(
            record,
            release,
            window_start,
            evaluated_at,
        )
        if timestamp is None:
            continue
        tool = str(record.get("tool") or "unknown")
        current_tool_samples[tool].append((record, timestamp))
        if tool == "recall_context":
            mode = str(record.get("mode") or "unknown")
            current_mode_samples[mode].append((record, timestamp))

    status["latency"]["by_tool"] = {
        tool: _latency_summary(values)
        for tool, values in sorted(history.tools.items())
    }
    status["latency"]["recall_by_mode"] = {
        mode: _latency_summary(values)
        for mode, values in sorted(history.modes.items())
    }
    status["latency"]["recall_stages_by_mode"] = {
        mode: {
            stage: _latency_summary(values)
            for stage, values in sorted(stages.items())
        }
        for mode, stages in sorted(history.stages.items())
    }
    status["recent_events"] = [_safe_record(record) for record in history.recent]
    status["recent_errors"] = list(recent_errors)
    current_release = build_current_release_summary(
        release,
        current_tool_samples,
        current_mode_samples,
        window_start,
        evaluated_at,
    )
    current_release["slo"] = evaluate_metrics(
        load_policy(),
        {
            "latency": current_release["latency"],
            "capture_outcomes": current_release["capture_outcomes"],
            "recall_degradations": current_release["recall_degradations"],
        },
    )
    historical = {
        "sample_count": status["tool_calls"]["total"],
        "latency": status["latency"],
        "capture_outcomes": status["capture_outcomes"],
        "connector_events": status["connector_events"],
        "recall_degradations": status["recall_degradations"],
        "query_cache": status["query_cache"],
        "reranker": status["reranker"],
        "slo": evaluate_metrics(load_policy(), status),
    }
    status["current_release"] = current_release
    status["traffic_windows"] = traffic.summary()
    status["historical"] = historical
    status["slo"] = current_release["slo"]
    return status


def _empty_status() -> dict[str, Any]:
    return {
        "schema_version": METRICS_SCHEMA_VERSION,
        "metrics_path": METRICS_LOG_REL,
        "http_requests": {
            "total": 0,
            "by_method": {},
            "by_status": {},
            "duration_ms_total": 0,
        },
        "tool_calls": {
            "total": 0,
            "ok": 0,
            "error": 0,
            "by_tool": {},
            "duration_ms_total": 0,
        },
        "writes": {
            "total": 0,
            "ok": 0,
            "error": 0,
            "by_type": {},
        },
        "embedding_reindexes": {
            "total": 0,
            "ok": 0,
            "error": 0,
            "updated": 0,
            "remaining": 0,
        },
        "eval_runs": {
            "total": 0,
            "ok": 0,
            "error": 0,
            "by_name": {},
        },
        "latency": {
            "window_size": ROLLING_WINDOW_SIZE,
            "by_tool": {},
            "recall_by_mode": {},
            "recall_stages_by_mode": {},
        },
        "capture_outcomes": {
            "total": 0,
            "by_outcome": {},
        },
        "connector_events": {
            "total": 0,
            "by_outcome": {},
            "by_connector": {},
            "by_reason": {},
        },
        "recall_degradations": {
            "total": 0,
            "by_mode": {},
            "by_reason": {},
        },
        "query_cache": {},
        "reranker": {},
        "recent_events": [],
        "recent_errors": [],
        "slo": evaluate_metrics(load_policy(), {}),
    }


def _safe_fields(fields: dict[str, Any]) -> dict[str, Any]:
    safe: dict[str, Any] = {}
    for key, value in fields.items():
        if str(key).lower() in PRIVATE_FIELD_NAMES:
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            safe[key] = value
        elif isinstance(value, dict):
            safe[key] = {
                str(sub_key): sub_value
                for sub_key, sub_value in value.items()
                if str(sub_key).lower() not in PRIVATE_FIELD_NAMES
                and (isinstance(sub_value, (str, int, float, bool)) or sub_value is None)
            }
    return safe


def _safe_record(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "ts": record.get("ts"),
        "event": record.get("event"),
        **_safe_fields(
            {
                key: value
                for key, value in record.items()
                if key not in {"ts", "event"}
            }
        ),
    }


def _recent_failure(record: dict[str, Any], start: datetime, end: datetime) -> bool:
    """Require dated operational failure evidence, independently of successes."""
    raw = record.get("ts")
    if not isinstance(raw, str):
        return False
    try:
        timestamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if timestamp.tzinfo is None or not start <= timestamp <= end:
            return False
    except (ValueError, OverflowError):
        return False
    status = record.get("status")
    http_error = (
        isinstance(status, int) and not isinstance(status, bool) and status >= 400
    ) or (isinstance(status, str) and status.isascii() and status.isdigit()
          and len(status) <= 3 and int(status) >= 400)
    return record.get("ok") is False or http_error


def nearest_rank_percentile(values: list[int] | deque[int], percentile: float) -> int:
    if not values:
        return 0
    ordered = sorted(int(value) for value in values)
    bounded = min(1.0, max(0.0, float(percentile)))
    rank = max(1, math.ceil(bounded * len(ordered)))
    return ordered[rank - 1]


def _latency_summary(values: deque[int]) -> dict[str, int]:
    return {
        "count": len(values),
        "p50_ms": nearest_rank_percentile(values, 0.50),
        "p95_ms": nearest_rank_percentile(values, 0.95),
        "p99_ms": nearest_rank_percentile(values, 0.99),
    }


def _accumulate_operational_tool_metrics(
    status: dict[str, Any],
    record: dict[str, Any],
    tool_durations: dict[str, deque[int]],
    recall_mode_durations: dict[str, deque[int]],
    recall_stage_durations: dict[str, dict[str, deque[int]]],
) -> None:
    tool = str(record.get("tool") or "unknown")
    duration = max(0, int(record.get("duration_ms") or 0))
    tool_durations[tool].append(duration)

    if tool == "capture_memory":
        accumulate_capture_outcome(status["capture_outcomes"], record)

    if tool == "ingest_connector_event":
        outcome = str(record.get("outcome") or "").strip()
        connector = str(record.get("connector") or "").strip()
        reason = str(
            record.get("quarantine_reason") or ""
        ).strip()
        if outcome:
            status["connector_events"]["total"] += 1
            _increment(
                status["connector_events"]["by_outcome"],
                outcome,
            )
            if connector:
                _increment(
                    status["connector_events"]["by_connector"],
                    connector,
                )
            if reason:
                _increment(
                    status["connector_events"]["by_reason"],
                    reason,
                )

    if tool != "recall_context":
        return
    mode = str(record.get("mode") or "unknown")
    recall_mode_durations[mode].append(duration)
    for key, value in record.items():
        if (
            not key.startswith("stage_")
            or not key.endswith("_ms")
            or not isinstance(value, (int, float))
            or isinstance(value, bool)
        ):
            continue
        stage = key[len("stage_") : -len("_ms")]
        recall_stage_durations[mode][stage].append(
            max(0, int(value))
        )
    cache_status = str(record.get("cache_status") or "").strip()
    if cache_status:
        _increment(status["query_cache"], cache_status)
    rerank_status = str(record.get("rerank_status") or "").strip()
    if rerank_status:
        _increment(status["reranker"], rerank_status)
    if not bool(record.get("degraded")):
        return
    status["recall_degradations"]["total"] += 1
    _increment(status["recall_degradations"]["by_mode"], mode)
    raw_reasons = str(record.get("degraded_reasons") or "")
    for reason in {
        value.strip()
        for value in raw_reasons.replace(",", "|").split("|")
        if value.strip()
    }:
        _increment(status["recall_degradations"]["by_reason"], reason)


def _increment(mapping: dict[str, int], key: Any, amount: int = 1) -> None:
    safe_key = str(key)
    mapping[safe_key] = int(mapping.get(safe_key, 0)) + amount


def _accumulate_http(target: dict[str, Any], record: dict[str, Any]) -> None:
    target["total"] += 1
    target["duration_ms_total"] += int(record.get("duration_ms") or 0)
    _increment(target["by_method"], record.get("method", "unknown"))
    _increment(target["by_status"], record.get("status", "unknown"))


def _accumulate_tool(target: dict[str, Any], record: dict[str, Any]) -> None:
    target["total"] += 1
    ok = bool(record.get("ok"))
    target["ok" if ok else "error"] += 1
    duration = int(record.get("duration_ms") or 0)
    target["duration_ms_total"] += duration
    tool = str(record.get("tool") or "unknown")
    by_tool = target["by_tool"].setdefault(
        tool,
        {"total": 0, "ok": 0, "error": 0, "duration_ms_total": 0},
    )
    by_tool["total"] += 1
    by_tool["ok" if ok else "error"] += 1
    by_tool["duration_ms_total"] += duration


def _accumulate_write(target: dict[str, Any], record: dict[str, Any]) -> None:
    target["total"] += 1
    ok = bool(record.get("ok"))
    target["ok" if ok else "error"] += 1
    _increment(target["by_type"], record.get("page_type", "unknown"))


def _accumulate_embedding(target: dict[str, Any], record: dict[str, Any]) -> None:
    target["total"] += 1
    ok = bool(record.get("ok"))
    target["ok" if ok else "error"] += 1
    target["updated"] += int(record.get("updated") or 0)
    target["remaining"] = int(record.get("remaining") or 0)


def _accumulate_eval(target: dict[str, Any], record: dict[str, Any]) -> None:
    target["total"] += 1
    ok = bool(record.get("ok"))
    target["ok" if ok else "error"] += 1
    name = str(record.get("name") or "unknown")
    by_name = target["by_name"].setdefault(
        name,
        {"total": 0, "ok": 0, "error": 0, "case_count": 0, "duration_ms_total": 0},
    )
    by_name["total"] += 1
    by_name["ok" if ok else "error"] += 1
    by_name["case_count"] += int(record.get("case_count") or 0)
    by_name["duration_ms_total"] += int(record.get("duration_ms") or 0)
