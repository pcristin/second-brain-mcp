"""Request-scoped generation pinning for coherent recall results."""

from __future__ import annotations

from threading import Lock
from typing import Any

from .recall_diagnostics import record_recall_diagnostic


class RequestRerankMemo:
    """Reuse provider output only for identical candidates within a single query."""
    def __init__(self):
        self.candidates = None
        self.reranked = None

    def remember(self, candidates, reranked):
        if getattr(reranked, "rerank_status", "succeeded") == "succeeded":
            self.candidates = candidates
            self.reranked = reranked

    def lookup(self, candidates):
        replay = getattr(self.reranked, "replay", None)
        if replay is not None:
            return replay.apply(candidates)
        return self.reranked if self.candidates == candidates else None


class RecallSourceGeneration:
    def __init__(self) -> None:
        self._lock = Lock()
        self._generation: int | None = None
        self._changed = False

    def observe(self, generation: int, phase: str = "local") -> bool:
        with self._lock:
            if self._generation is None:
                self._generation = generation
            elif self._generation != generation and not self._changed:
                record_recall_diagnostic("generation_changed", phase=phase)
                self._changed = True
            return not self._changed


def empty_generation_changed_result(query: str) -> dict[str, Any]:
    return {
        "mode": "lexical_only",
        "query": query,
        "recommended_context": [],
        "recent_context": [],
        "related_context": [],
        "missing_signals": ["source_generation_changed"],
        "_ranked_context": [],
        "_recent_paths": [],
    }


def rank_pinned_signals(
    context: Any,
    source_generation: RecallSourceGeneration,
    request: Any,
    local_signals: dict[str, Any],
    semantic_results: list[dict[str, Any]],
    with_refresh_memo: Any,
) -> dict[str, Any]:
    with context.read_snapshot() as current_generation:
        if not source_generation.observe(current_generation, "ranking"):
            return empty_generation_changed_result(request.query)
        return with_refresh_memo(
            context.rank_signals,
            request,
            local_signals,
            semantic_results,
        )


def finalize_pinned_response(
    context: Any,
    source_generation: RecallSourceGeneration,
    result: dict[str, Any],
) -> dict[str, Any]:
    with context.read_snapshot() as current_generation:
        phase = "verification" if "verification" in result else "finalization"
        if not source_generation.observe(current_generation, phase):
            return mark_generation_changed(result)
        return result


def mark_generation_changed(result: dict[str, Any]) -> dict[str, Any]:
    for field in ("recommended_context", "recent_context", "related_context"):
        result[field] = []
    for field in ("verification", "conflicts", "temporal_warnings", "retrieval_selection"):
        result.pop(field, None)
    missing = result.setdefault("missing_signals", [])
    if "source_generation_changed" not in missing:
        missing.append("source_generation_changed")
    reasons = result.setdefault("degraded_reasons", [])
    if "source_generation_changed" not in reasons:
        reasons.append("source_generation_changed")
    result["degraded"] = True
    return result
