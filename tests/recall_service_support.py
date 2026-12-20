from __future__ import annotations

import time
from typing import Any

from second_brain_mcp.provider_scheduler import ProviderCallScheduler
from second_brain_mcp.recall_service import RecallPorts, RecallRequest


TEST_PROVIDER_SCHEDULER = ProviderCallScheduler(
    max_in_flight=4,
    admission_timeout_seconds=0.01,
    minimum_budget_seconds=0.001,
)


def local_candidates(count: int = 3) -> list[dict[str, Any]]:
    return [
        {
            "path": f"wiki/projects/item-{index:02d}.md",
            "title": f"Item {index:02d}",
            "snippet": f"Alpha context {index}.",
            "score": 1.0 / (index + 1),
            "rank_signals": ["lexical"],
        }
        for index in range(count)
    ]


def rank_without_local_candidates(
    request: RecallRequest,
    signals: dict[str, Any],
    _semantic_results: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "mode": "lexical_only",
        "query": request.query,
        "recommended_context": [],
        "recent_context": [],
        "related_context": [],
        "missing_signals": list(signals.get("missing_signals", [])),
        "_ranked_context": [],
        "_recent_paths": [],
    }


class RecallFixture:
    def __init__(
        self,
        *,
        cached_embedding: list[float] | None = None,
        embed_delay: float = 0.0,
        local_delay: float = 0.0,
        rerank_delay: float = 0.0,
        candidate_count: int = 3,
        rerank_error: Exception | None = None,
    ) -> None:
        self.cached_embedding = cached_embedding
        self.embed_delay = embed_delay
        self.local_delay = local_delay
        self.rerank_delay = rerank_delay
        self.candidate_count = candidate_count
        self.rerank_error = rerank_error
        self.embed_calls = 0
        self.semantic_calls = 0
        self.rerank_calls: list[list[dict[str, Any]]] = []
        self.rerank_timeouts: list[float] = []
        self.cache_puts = 0

    def ports(self) -> RecallPorts:
        return RecallPorts(
            embedding_model="model-a",
            embedding_dimensions=3,
            gather_local=self.gather_local,
            cache_get=lambda _query, _model, _dimensions: self.cached_embedding,
            cache_put=self.cache_put,
            embed_query=self.scheduled_embed_query,
            semantic_results=self.semantic_results,
            rank_signals=self.rank_signals,
            rerank=self.scheduled_rerank,
        )

    def scheduled_embed_query(
        self,
        query: str,
        timeout_seconds: float,
    ) -> list[float]:
        return TEST_PROVIDER_SCHEDULER.call(
            lambda remaining: self.embed_query(query, remaining),
            timeout_seconds=timeout_seconds,
        )

    def scheduled_rerank(
        self,
        query: str,
        candidates: list[dict[str, Any]],
        limit: int,
        timeout_seconds: float,
    ) -> list[dict[str, Any]]:
        return TEST_PROVIDER_SCHEDULER.call(
            lambda remaining: self.rerank(
                query,
                candidates,
                limit,
                remaining,
            ),
            timeout_seconds=timeout_seconds,
        )

    def gather_local(self, _request: RecallRequest) -> dict[str, Any]:
        if self.local_delay:
            time.sleep(self.local_delay)
        return {
            "local_candidates": local_candidates(self.candidate_count),
            "missing_signals": [],
        }

    def cache_put(
        self,
        _query: str,
        _model: str,
        _dimensions: int,
        _embedding: list[float],
    ) -> None:
        self.cache_puts += 1

    def embed_query(self, _query: str, _timeout_seconds: float) -> list[float]:
        self.embed_calls += 1
        if self.embed_delay:
            time.sleep(self.embed_delay)
        return [1.0, 0.0, 0.0]

    def semantic_results(
        self,
        _embedding: list[float],
        _limit: int,
    ) -> list[dict[str, Any]]:
        self.semantic_calls += 1
        return [
            {
                "path": "wiki/projects/item-00.md",
                "title": "Item 00",
                "snippet": "Alpha semantic context.",
                "score": 0.99,
                "rank_signals": ["semantic"],
            }
        ]

    def rank_signals(
        self,
        request: RecallRequest,
        signals: dict[str, Any],
        semantic_results: list[dict[str, Any]],
    ) -> dict[str, Any]:
        ranked = list(signals["local_candidates"])
        if semantic_results:
            ranked[0] = {
                **ranked[0],
                "semantic_score": semantic_results[0]["score"],
                "rank_signals": ["semantic", "lexical"],
            }
        return {
            "mode": "hybrid" if semantic_results else "lexical_only",
            "query": request.query,
            "recommended_context": ranked[: request.limit],
            "recent_context": [],
            "related_context": ranked[request.limit : request.limit * 2],
            "missing_signals": list(signals["missing_signals"]),
            "_ranked_context": ranked,
            "_recent_paths": [],
        }

    def rerank(
        self,
        _query: str,
        candidates: list[dict[str, Any]],
        _limit: int,
        timeout_seconds: float,
    ) -> list[dict[str, Any]]:
        self.rerank_calls.append(candidates)
        self.rerank_timeouts.append(timeout_seconds)
        if self.rerank_delay:
            time.sleep(self.rerank_delay)
        if self.rerank_error is not None:
            raise self.rerank_error
        return list(reversed(candidates))
