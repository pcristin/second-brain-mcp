"""Private, allowlisted per-call diagnostics for recall profiling."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import math
import threading
import time
from typing import Any, Iterator


GENERATION_PHASES = {"local", "semantic", "ranking", "finalization", "verification", "attribution"}


_EVENT_FIELDS = {
    "capture_overlap_snapshot": {},
    "generation_changed": {"phase": "generation_phase"},
    "write_step": {"step": "write_step", "duration_ms": "number"},
    "local_step": {"step": "local_step", "duration_ms": "number"},
    "balanced_phase": {"duration_ms": "number"},
    "rerank_plan": {
        "elapsed_before_rerank_ms": "number",
        "timeout_ms": "number",
        "candidate_count": "integer",
        "limiting_budget": "budget",
        "reason": "plan_reason",
    },
    "provider_call": {
        "kind": "provider_kind",
        "admission_wait_ms": "number",
        "operation_wait_ms": "number",
        "outcome": "provider_outcome",
    },
    "rerank_payload": {"payload_bytes": "integer"},
    "semantic_scan": {"row_count": "integer"},
}
LOCAL_RECALL_STEPS = frozenset({
    "source_lock", "freshness", "freshness_wait", "freshness_scan", "freshness_update",
    "lexical", "entity", "type", "graph", "recent", "embedding_count",
})
WRITE_STEPS = frozenset({"source_wait", "source_held", "preflight", "history", "git_commit",
                         "git_index", "triage_prepare", "triage_activate"})
_ENUMS = {
    "write_step": WRITE_STEPS,
    "generation_phase": GENERATION_PHASES,
    "local_step": LOCAL_RECALL_STEPS,
    "budget": {"hard_deadline", "target_latency", "stage_cap", "none"},
    "plan_reason": {"planned", "budget_exhausted", "insufficient_candidates"},
    "provider_kind": {"embedding", "rerank", "provider"},
    "provider_outcome": {"success", "provider_busy", "deadline_exhausted", "error"},
}


@dataclass
class RecallDiagnosticTrace:
    _events: list[dict[str, Any]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def record(self, event: str, **values: Any) -> None:
        schema = _EVENT_FIELDS.get(event)
        if schema is None:
            return
        safe: dict[str, Any] = {"event": event}
        for key, kind in schema.items():
            value = values.get(key)
            if kind == "integer" and isinstance(value, int) and not isinstance(value, bool):
                safe[key] = max(0, value)
            elif kind == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
                if math.isfinite(float(value)):
                    safe[key] = round(max(0.0, float(value)), 3)
            elif kind in _ENUMS and isinstance(value, str) and value in _ENUMS[kind]:
                safe[key] = value
        with self._lock:
            self._events.append(safe)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(event) for event in self._events]


_CURRENT_TRACE: ContextVar[RecallDiagnosticTrace | None] = ContextVar(
    "second_brain_recall_diagnostic_trace",
    default=None,
)


@contextmanager
def capture_recall_diagnostics() -> Iterator[RecallDiagnosticTrace]:
    trace = RecallDiagnosticTrace()
    token = _CURRENT_TRACE.set(trace)
    try:
        yield trace
    finally:
        _CURRENT_TRACE.reset(token)


def current_recall_diagnostic_trace() -> RecallDiagnosticTrace | None:
    return _CURRENT_TRACE.get()


def record_recall_diagnostic(
    event: str,
    *,
    trace: RecallDiagnosticTrace | None = None,
    **values: Any,
) -> None:
    active = trace if trace is not None else current_recall_diagnostic_trace()
    if active is not None:
        active.record(event, **values)


def record_balanced_phase_diagnostic(duration_ms: float) -> None:
    trace = current_recall_diagnostic_trace()
    if trace is not None:
        trace.record("balanced_phase", duration_ms=duration_ms)


def record_rerank_plan_diagnostic(
    elapsed_ms: float,
    timeout_ms: float,
    candidate_count: int,
    limiting_budget: str,
    reason: str,
) -> None:
    trace = current_recall_diagnostic_trace()
    if trace is not None:
        trace.record(
            "rerank_plan",
            elapsed_before_rerank_ms=elapsed_ms,
            timeout_ms=timeout_ms,
            candidate_count=candidate_count,
            limiting_budget=limiting_budget,
            reason=reason,
        )


def record_semantic_scan_diagnostic(row_count: int) -> None:
    trace = current_recall_diagnostic_trace()
    if trace is not None:
        trace.record("semantic_scan", row_count=row_count)


@contextmanager
def measure_local_recall_step(step: str) -> Iterator[None]:
    trace = current_recall_diagnostic_trace()
    if trace is None:
        yield
        return
    started = time.monotonic()
    try:
        yield
    finally:
        trace.record("local_step", step=step, duration_ms=(time.monotonic() - started) * 1000)


@contextmanager
def measure_write_step(step: str) -> Iterator[None]:
    """Measure writer work that can hold up a recall snapshot."""
    trace = current_recall_diagnostic_trace()
    if trace is None:
        yield
        return
    started = time.monotonic()
    try:
        yield
    finally:
        trace.record("write_step", step=step, duration_ms=(time.monotonic() - started) * 1000)
