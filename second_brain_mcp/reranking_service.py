"""Provider reranking with existing blend, fallback and timeout policy."""
from dataclasses import dataclass, replace
import inspect
import time
from typing import Any, Callable
from .embeddings import OpenAIHttpClient, compact_rerank_candidates
from .memory_taxonomy import taxonomy_metadata
from .reranker import RerankedItems, RerankResult, run_reranker
from . import local_reranker
from .recall_policy import DEFAULT_RERANK_MINIMUM_BUDGET_SECONDS


@dataclass(frozen=True)
class RerankingContext:
    provider_enabled: bool
    client: Callable[[], Any]
    enabled: Callable[[], bool]
    candidate_limit: Callable[[], int]
    models: Callable[[], list[str]]
    schedule: Callable[..., Any]
    call_fallback: Callable[..., RerankResult] | None = None
    maybe_rerank: Callable[..., list[dict]] | None = None


@dataclass(frozen=True)
class RerankingService:
    context: RerankingContext

    def maybe_rerank(
        self,
        query: str,
        ranked: list[dict[str, Any]],
        limit: int,
        timeout_seconds: float | None = None,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 50))
        if not self.context.provider_enabled or len(ranked) < 2 or not self.context.enabled():
            return ranked[:safe_limit]
        client = self.context.client()
        rerank = getattr(client, "rerank_results", None)
        if rerank is None:
            return ranked[:safe_limit]
        candidate_limit = max(safe_limit, self.context.candidate_limit())
        candidates = ranked[:candidate_limit]
        payload_candidates = _provider_candidates(candidates)
        rerank_result = (self.context.call_fallback or self.call_with_fallback)(
            rerank,
            query,
            payload_candidates,
            {item["path"] for item in candidates},
            timeout_seconds=timeout_seconds,
        )
        rerank_scores = rerank_result.scores
        if not rerank_scores:
            return RerankedItems(
                ranked[:safe_limit],
                status=rerank_result.status,
                failure_code=rerank_result.failure_code,
                attempts=rerank_result.attempts,
            )

        ranked_items = _blend_scores(ranked, candidates, safe_limit, rerank_result)
        if rerank_result.status == "succeeded" and len(candidates) == len(ranked) == safe_limit:
            # An injected provider may use base score and unabridged text.
            # The HTTP provider receives its own compact, ordered projection.
            projection = (compact_rerank_candidates
                          if getattr(rerank, "__func__", None) is OpenAIHttpClient.rerank_results
                          else _provider_candidates)
            ranked_items.replay = RerankReplay(projection, projection(candidates), rerank_result)
        return ranked_items


    @staticmethod
    def valid_scores(raw_scores: Any, allowed_paths: set[str]) -> dict[str, float]:
        if not isinstance(raw_scores, list):
            return {}
        scores: dict[str, float] = {}
        for item in raw_scores:
            if not isinstance(item, dict):
                return {}
            path = str(item.get("path", ""))
            if path not in allowed_paths:
                continue
            value = item.get("score")
            if not isinstance(value, (int, float)):
                return {}
            scores[path] = max(0.0, min(1.0, float(value)))
        if set(scores) != allowed_paths:
            return {}
        return scores


    def call_with_fallback(
        self,
        rerank: Any,
        query: str,
        payload_candidates: list[dict[str, Any]],
        allowed_paths: set[str],
        *,
        timeout_seconds: float | None = None,
    ) -> RerankResult:
        parameters = inspect.signature(rerank).parameters

        def scheduled_rerank(
            request_query: str,
            request_candidates: list[dict[str, Any]],
            model: str,
            timeout_seconds: float,
        ) -> list[dict[str, Any]]:
            def invoke_with_budget(budget: float) -> list[dict[str, Any]]:
                arguments = (request_query, request_candidates, model)
                if "timeout_seconds" in parameters:
                    return rerank(*arguments, timeout_seconds=budget)
                return rerank(*arguments)

            return self.context.schedule(
                invoke_with_budget,
                timeout_seconds=timeout_seconds,
                diagnostic_kind="rerank",
            )

        return run_reranker(
            scheduled_rerank,
            query,
            payload_candidates,
            self.context.models(),
            deadline_seconds=(
                max(0.0, float(timeout_seconds))
                if timeout_seconds is not None
                else 60.0
            ),
        )


    def rerank_recall(
        self,
        query: str,
        candidates: list[dict[str, Any]],
        limit: int,
        timeout_seconds: float,
    ) -> list[dict[str, Any]]:
        candidate_limit = self.context.candidate_limit()
        if (local_reranker.directory() and self.context.provider_enabled
                and self.context.enabled() and len(candidates) >= 2):
            return self._local_first(query, candidates[:candidate_limit], limit, timeout_seconds)
        return self._provider_recall(query, candidates, limit, timeout_seconds)

    def _local_first(self, query, selected, limit, timeout_seconds):
        deadline = time.monotonic() + timeout_seconds
        payload = compact_rerank_candidates(selected)
        result = local_reranker.score(query, payload, timeout_seconds)
        if not result.scores:
            ranked = RerankedItems(selected[:limit], status=result.status,
                                   failure_code=result.failure_code, attempts=result.attempts)
            ranked.route = "local"
            return ranked
        ranked = _blend_scores(selected, selected, limit, result)
        ranked.route = "local"
        # Compare the independent top choices before blending. A tie keeps
        # the original order. Never start a second full timeout window.
        winner = max(result.scores, key=result.scores.get)
        remaining = deadline - time.monotonic()
        if (local_reranker.provider_on_disagreement() and winner != selected[0]["path"]
                and remaining >= DEFAULT_RERANK_MINIMUM_BUDGET_SECONDS):
            second = self._provider_recall(query, selected, limit, remaining)
            if isinstance(second, RerankedItems):
                route = "local_then_provider"
                if second.rerank_status == "succeeded":
                    second.rerank_attempts += result.attempts
                    second.route = route
                    if second.replay:
                        second.replay = replace(second.replay, route=route)
                    return second
                ranked.route = route
                ranked.rerank_status = "degraded"
                ranked.rerank_failure_code = second.rerank_failure_code or "api_error"
                ranked.rerank_attempts += second.rerank_attempts
                return ranked
        if len(selected) == limit:
            ranked.replay = RerankReplay(compact_rerank_candidates, payload, result, ranked.route)
        return ranked

    def _provider_recall(self, query, candidates, limit, timeout_seconds):
        candidate_limit = self.context.candidate_limit()
        reranked = (self.context.maybe_rerank or self.maybe_rerank)(
            query,
            candidates[:candidate_limit],
            min(int(limit), candidate_limit),
            timeout_seconds=timeout_seconds,
        )
        client = self.context.client() if self.context.provider_enabled else None
        reranker_expected = (
            self.context.provider_enabled
            and self.context.enabled()
            and client is not None
            and hasattr(client, "rerank_results")
            and len(candidates) >= 2
        )
        if not reranker_expected:
            return RerankedItems(
                reranked,
                status="disabled",
                failure_code="",
                attempts=0,
            )
        if (
            not isinstance(reranked, RerankedItems)
            and not any(
            "reranker" in item.get("rank_signals", [])
            for item in reranked
            )
        ):
            raise ValueError("OpenAI reranker returned no valid complete ranking")
        return reranked


def _provider_candidates(candidates):
    return [
        {
            "path": item["path"],
            "title": item.get("title", ""),
            **taxonomy_metadata(item),
            "snippet": item.get("snippet", ""),
            "score": float(item.get("score", 0.0)),
        }
        for item in candidates
    ]


@dataclass(frozen=True)
class RerankReplay:
    projection: Callable
    inputs: list[dict]
    result: RerankResult
    route: str = ""

    def apply(self, candidates):
        if self.projection(candidates) != self.inputs:
            return None
        # Only the provider scores survive the generation change. Reblend
        # current local scores, signals and evidence on the new snapshot.
        replay = _blend_scores(candidates, candidates, len(candidates), self.result)
        replay.route = self.route
        return replay


def _blend_scores(ranked, candidates, safe_limit, rerank_result):
    rerank_scores = rerank_result.scores
    base_values = [float(item.get("score", 0.0)) for item in candidates]
    min_base = min(base_values)
    max_base = max(base_values)
    adjusted = []
    for item in candidates:
        path = item["path"]
        base = float(item.get("score", 0.0))
        if max_base == min_base:
            base_norm = 0.5
        else:
            base_norm = (base - min_base) / (max_base - min_base)
        if path in rerank_scores:
            rerank_score = rerank_scores[path]
            score = (0.45 * base_norm) + (0.55 * rerank_score)
        else:
            score = base_norm
        signals = list(item.get("rank_signals", []))
        if path in rerank_scores and "reranker" not in signals:
            signals.append("reranker")
        adjusted.append({**item, "score": score, "rank_signals": signals})
    adjusted_paths = {item["path"] for item in adjusted}
    tail = [item for item in ranked[len(candidates):] if item["path"] not in adjusted_paths]
    return RerankedItems(
        sorted(
            [*adjusted, *tail],
            key=lambda item: (-float(item.get("score", 0.0)), item["path"]),
        )[:safe_limit],
        status=rerank_result.status,
        failure_code=rerank_result.failure_code,
        attempts=rerank_result.attempts,
    )
