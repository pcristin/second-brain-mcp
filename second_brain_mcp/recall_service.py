"""Latency-bounded orchestration for fast and balanced memory recall."""

from __future__ import annotations

import time
from concurrent.futures import Future, TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import Any, Callable

from .recall_policy import (
    DEFAULT_BALANCED_TARGET_SECONDS,
    DEFAULT_RERANK_CANDIDATE_CAP,
    DEFAULT_RERANK_MINIMUM_BUDGET_SECONDS,
    DEFAULT_RERANK_STAGE_CAP_SECONDS,
    plan_rerank,
)
from .provider_scheduler import ProviderBusyError
from .recall_diagnostics import (
    record_balanced_phase_diagnostic,
    record_rerank_plan_diagnostic,
    record_semantic_scan_diagnostic,
)
from .recall_local import (
    LOCAL_RECALL_EXECUTOR as _LOCAL_RECALL_EXECUTOR,
    LOCAL_RECALL_SLOTS as _LOCAL_RECALL_SLOTS,
    LOCAL_RECALL_WORKERS as _LOCAL_RECALL_WORKERS,
    submit_timed_local_recall,
)
from .recall_generation import RequestRerankMemo
from .recall_request import RecallRequest, normalize_recall_request


@dataclass(frozen=True)
class RecallPorts:
    embedding_model: str
    embedding_dimensions: int
    gather_local: Callable[[RecallRequest], dict[str, Any]]
    cache_get: Callable[[str, str, int], list[float] | None]
    cache_put: Callable[[str, str, int, list[float]], None]
    embed_query: Callable[[str, float], list[float]]
    semantic_results: Callable[[list[float], int], list[dict[str, Any]]]
    rank_signals: Callable[
        [RecallRequest, dict[str, Any], list[dict[str, Any]]],
        dict[str, Any],
    ]
    rerank: Callable[
        [str, list[dict[str, Any]], int, float],
        list[dict[str, Any]],
    ]
    rerank_candidate_cap: int = DEFAULT_RERANK_CANDIDATE_CAP
    finalize_response: Callable[[dict[str, Any]], dict[str, Any]] | None = None


def recall_context(
    request: RecallRequest,
    ports: RecallPorts,
    *,
    deadline_seconds: float = 8.0,
    target_latency_seconds: float = DEFAULT_BALANCED_TARGET_SECONDS,
    rerank_max_seconds: float = DEFAULT_RERANK_STAGE_CAP_SECONDS,
    rerank_minimum_seconds: float = DEFAULT_RERANK_MINIMUM_BUDGET_SECONDS,
    rerank_memo: RequestRerankMemo | None = None,
) -> dict[str, Any]:
    mode = str(request.mode or "fast").strip().lower()
    if mode not in {"fast", "balanced"}:
        raise ValueError(f"invalid recall mode: {mode}")
    request = normalize_recall_request(request, mode=mode)
    started = time.monotonic()
    deadline = started + max(0.001, float(deadline_seconds))
    timings = {
        "local": 0,
        "embedding": 0,
        "semantic": 0,
        "ranking": 0,
        "rerank": 0,
    }
    degraded_reasons: list[str] = []
    cache_status = "disabled"
    rerank_status = "skipped"
    rerank_failure_code = ""
    rerank_attempts = 0

    if mode == "balanced" and request.include_semantic and request.query:
        local_signals, semantic_results, cache_status = _balanced_signals(
            request,
            ports,
            deadline,
            timings,
            degraded_reasons,
        )
    else:
        local_started = time.monotonic()
        local_signals = ports.gather_local(request)
        timings["local"] = _elapsed_ms(local_started)
        semantic_results, cache_status = _fast_semantic_results(
            request,
            ports,
            timings,
            degraded_reasons,
        )

    # On a search failure keep the fallback candidates available for
    # inspection. An incomplete lookup cannot justify abstaining.
    if mode == "fast" and degraded_reasons:
        local_signals = {**local_signals, "incomplete_lookup": True}
    ranking_started = time.monotonic()
    ranked_result = ports.rank_signals(request, local_signals, semantic_results)
    timings["ranking"] = _elapsed_ms(ranking_started)

    ranked_context = list(ranked_result.pop("_ranked_context", []))
    recent_paths = set(ranked_result.pop("_recent_paths", []))
    if mode == "balanced" and semantic_results and len(ranked_context) >= 2:
        elapsed_before_rerank = max(0.0, time.monotonic() - started)
        hard_remaining = _remaining_seconds(deadline)
        plan = plan_rerank(
            requested_limit=request.limit,
            available_candidates=len(ranked_context),
            elapsed_seconds=elapsed_before_rerank,
            hard_remaining_seconds=hard_remaining,
            candidate_cap=ports.rerank_candidate_cap,
            target_seconds=target_latency_seconds,
            stage_cap_seconds=rerank_max_seconds,
            minimum_budget_seconds=rerank_minimum_seconds,
        )
        record_rerank_plan_diagnostic(
            elapsed_before_rerank * 1000,
            plan.timeout_seconds * 1000,
            plan.candidate_limit,
            plan.limiting_budget,
            plan.reason,
        )
        previous = rerank_memo.lookup(ranked_context[:plan.candidate_limit]) if rerank_memo else None
        if not plan.should_rerank and previous is None:
            rerank_status = "not_attempted"
            rerank_failure_code = "deadline_exhausted"
            _add_reason(degraded_reasons, "rerank_budget_exhausted")
        else:
            ranked_context, rerank_status, rerank_failure_code, rerank_attempts = (
                _execute_rerank(
                    request,
                    ports,
                    ranked_context,
                    plan.candidate_limit,
                    plan.timeout_seconds,
                    timings,
                    degraded_reasons,
                    previous=previous, rerank_memo=rerank_memo,
                    selection=ranked_result.get("retrieval_selection"),
                )
            )

    if ranked_context:
        ranked_result["recommended_context"] = ranked_context[: request.limit]
        # Keep unrelated recent pages browsable without sending them to the
        # reranker or verifier as query evidence.
        matched_paths = {hit.get("path") for hit in ranked_context}
        recent_only = [item for item in ranked_result.get("recent_context", [])
                       if item.get("path") not in matched_paths]
        matched_recent = [
            item
            for item in ranked_context
            if item.get("path") in recent_paths
        ]
        ranked_result["recent_context"] = (matched_recent + recent_only)[: request.limit]
        ranked_result["related_context"] = ranked_context[
            request.limit : request.limit * 2
        ]

    missing_signals = ranked_result.setdefault("missing_signals", [])
    if request.include_semantic and request.query and not semantic_results:
        missing = (
            "semantic_cache_miss"
            if mode == "fast"
            else "semantic_unavailable"
        )
        if missing not in missing_signals:
            missing_signals.append(missing)

    timings["total"] = _elapsed_ms(started)
    ranked_result.update(
        {
            "mode_requested": mode,
            "mode_used": (
                "balanced"
                if mode == "balanced" and bool(semantic_results)
                else "fast"
            ),
            "degraded": bool(degraded_reasons),
            "degraded_reasons": degraded_reasons,
            "stage_timings_ms": timings,
            "cache_status": cache_status,
            "rerank_status": rerank_status,
            "rerank_failure_code": rerank_failure_code,
            "rerank_attempts": rerank_attempts,
        }
    )
    if ports.finalize_response is not None:
        return ports.finalize_response(ranked_result)
    return ranked_result


def _execute_rerank(
    request: RecallRequest,
    ports: RecallPorts,
    ranked_context: list[dict[str, Any]],
    candidate_limit: int,
    timeout_seconds: float,
    timings: dict[str, int],
    degraded_reasons: list[str],
    *, previous=None, rerank_memo=None, selection=None,
) -> tuple[list[dict[str, Any]], str, str, int]:
    rerank_status = "skipped"
    rerank_failure_code = ""
    rerank_attempts = 0
    candidates = ranked_context[:candidate_limit]
    rerank_started = time.monotonic()
    try:
        reranked = previous
        if reranked is None:
            reranked = ports.rerank(request.query, candidates, len(candidates), timeout_seconds)
            if rerank_memo is not None:
                rerank_memo.remember(candidates, reranked)
        rerank_status = str(
            getattr(reranked, "rerank_status", "succeeded")
        )
        rerank_failure_code = str(
            getattr(reranked, "rerank_failure_code", "")
        )
        rerank_attempts = int(
            getattr(reranked, "rerank_attempts", 0) if previous is None else 0
        )
        route = getattr(reranked, "route", "")
        if route and selection is not None:
            selection["rerank_route"] = route
        if rerank_failure_code == "deadline_exhausted":
            rerank_status = "timeout"
            _add_reason(degraded_reasons, "rerank_timeout")
        if rerank_failure_code != "deadline_exhausted" or route == "local_then_provider":
            ranked_context = _cohere_ranked_scores(
                _merge_reranked(
                    reranked,
                    ranked_context,
                    candidate_limit,
                )
            )
        if rerank_failure_code == "provider_busy":
            _add_reason(degraded_reasons, "provider_busy")
        elif rerank_failure_code and rerank_failure_code != "deadline_exhausted":
            _add_reason(
                degraded_reasons,
                f"rerank_{rerank_failure_code}",
            )
    except ProviderBusyError:
        _add_reason(degraded_reasons, "provider_busy")
        rerank_status = "degraded"
        rerank_failure_code = "provider_busy"
    except TimeoutError:
        _add_reason(degraded_reasons, "rerank_timeout")
        rerank_status = "timeout"
        rerank_failure_code = "deadline_exhausted"
    except Exception:
        _add_reason(degraded_reasons, "rerank_failure")
        rerank_status = "degraded"
        rerank_failure_code = "api_error"
    finally:
        timings["rerank"] = _elapsed_ms(rerank_started)
    return (
        ranked_context,
        rerank_status,
        rerank_failure_code,
        rerank_attempts,
    )


def _fast_semantic_results(
    request: RecallRequest,
    ports: RecallPorts,
    timings: dict[str, int],
    degraded_reasons: list[str],
) -> tuple[list[dict[str, Any]], str]:
    if not request.include_semantic or not request.query:
        return [], "disabled"
    try:
        embedding = ports.cache_get(
            request.query,
            ports.embedding_model,
            ports.embedding_dimensions,
        )
    except Exception:
        _add_reason(degraded_reasons, "query_cache_failure")
        return [], "error"
    if embedding is None:
        return [], "miss"
    semantic_started = time.monotonic()
    try:
        return (
            ports.semantic_results(
                embedding,
                max(request.limit * 3, 12),
            ),
            "hit",
        )
    except Exception:
        _add_reason(degraded_reasons, "semantic_cache_failure")
        return [], "error"
    finally:
        timings["semantic"] = _elapsed_ms(semantic_started)


def _balanced_signals(
    request: RecallRequest,
    ports: RecallPorts,
    deadline: float,
    timings: dict[str, int],
    degraded_reasons: list[str],
) -> tuple[dict[str, Any], list[dict[str, Any]], str]:
    local_started = time.monotonic()
    local_future = _submit_local_recall(ports.gather_local, request)
    if local_future is None:
        timings["local"] = 0
        _add_reason(degraded_reasons, "local_recall_busy")
        local_signals = _empty_local_signals(request)
        semantic_results, cache_status = _balanced_semantic_results(
            request,
            ports,
            deadline,
            timings,
            degraded_reasons,
        )
        record_balanced_phase_diagnostic(_elapsed_ms(local_started))
        return local_signals, semantic_results, cache_status

    semantic_results, cache_status = _balanced_semantic_results(
        request,
        ports,
        deadline,
        timings,
        degraded_reasons,
    )
    try:
        local_signals, local_work_ms = local_future.result(
            timeout=_remaining_seconds(deadline)
        )
    except FutureTimeout as exc:
        local_future.cancel()
        raise TimeoutError("local recall gathering exceeded its deadline") from exc
    timings["local"] = local_work_ms
    record_balanced_phase_diagnostic(_elapsed_ms(local_started))
    return local_signals, semantic_results, cache_status


def _empty_local_signals(request: RecallRequest) -> dict[str, Any]:
    return {
        "allowed_types": set(request.page_types),
        "lexical": [],
        "entity": [],
        "type": [],
        "graph": [],
        "recent": [],
        "missing_signals": ["local_recall_busy"],
    }


def _submit_local_recall(
    gather_local: Callable[[RecallRequest], dict[str, Any]],
    request: RecallRequest,
) -> Future[tuple[dict[str, Any], int]] | None:
    return submit_timed_local_recall(gather_local, request)


def _balanced_semantic_results(
    request: RecallRequest,
    ports: RecallPorts,
    deadline: float,
    timings: dict[str, int],
    degraded_reasons: list[str],
) -> tuple[list[dict[str, Any]], str]:
    semantic_started = time.monotonic()
    if _remaining_seconds(deadline) <= 0:
        _add_reason(degraded_reasons, "embedding_timeout")
        timings["embedding"] = 0
        return [], "timeout"
    try:
        semantic_work = _balanced_semantic_work(
            request,
            ports,
            deadline,
        )
        timings["embedding"] = semantic_work["embedding_ms"]
        timings["semantic"] = semantic_work["semantic_ms"]
        return semantic_work["results"], semantic_work["cache_status"]
    except ProviderBusyError:
        _add_reason(degraded_reasons, "provider_busy")
        return [], "busy"
    except TimeoutError:
        _add_reason(degraded_reasons, "embedding_timeout")
        timings["embedding"] = _elapsed_ms(semantic_started)
        return [], "timeout"
    except Exception:
        _add_reason(degraded_reasons, "embedding_failure")
        return [], "error"


def _balanced_semantic_work(
    request: RecallRequest,
    ports: RecallPorts,
    deadline: float,
) -> dict[str, Any]:
    embedding = ports.cache_get(
        request.query,
        ports.embedding_model,
        ports.embedding_dimensions,
    )
    embedding_ms = 0
    cache_status = "hit"
    if embedding is None:
        cache_status = "miss"
        embedding_started = time.monotonic()
        remaining = _remaining_seconds(deadline)
        if remaining <= 0:
            raise TimeoutError("embedding deadline elapsed")
        embedding = ports.embed_query(request.query, remaining)
        embedding_ms = _elapsed_ms(embedding_started)
        if time.monotonic() >= deadline:
            raise TimeoutError("embedding deadline elapsed")
        ports.cache_put(
            request.query,
            ports.embedding_model,
            ports.embedding_dimensions,
            embedding,
        )

    semantic_started = time.monotonic()
    results = ports.semantic_results(
        embedding,
        max(request.limit * 3, 12),
    )
    record_semantic_scan_diagnostic(len(results))
    return {
        "results": results,
        "embedding_ms": embedding_ms,
        "semantic_ms": _elapsed_ms(semantic_started),
        "cache_status": cache_status,
    }


def _merge_reranked(
    reranked: list[dict[str, Any]],
    ranked: list[dict[str, Any]],
    candidate_limit: int,
) -> list[dict[str, Any]]:
    allowed = {
        str(item.get("path", ""))
        for item in ranked[:candidate_limit]
    }
    selected = [
        item
        for item in reranked
        if str(item.get("path", "")) in allowed
    ]
    selected_paths = {str(item.get("path", "")) for item in selected}
    selected.extend(
        item
        for item in ranked[:candidate_limit]
        if str(item.get("path", "")) not in selected_paths
    )
    return [*selected, *ranked[candidate_limit:]]


def _cohere_ranked_scores(
    ranked: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep public scores monotonic with the final authoritative order."""
    coherent: list[dict[str, Any]] = []
    previous = 1.0
    for item in ranked:
        try:
            raw_score = float(item.get("score", 0.0))
        except (TypeError, ValueError):
            raw_score = 0.0
        score = max(0.0, min(raw_score, 1.0, previous))
        coherent.append({**item, "score": score})
        previous = score
    return coherent


def _remaining_seconds(deadline: float) -> float:
    return max(0.0, deadline - time.monotonic())


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))


def _add_reason(reasons: list[str], reason: str) -> None:
    if reason not in reasons:
        reasons.append(reason)
