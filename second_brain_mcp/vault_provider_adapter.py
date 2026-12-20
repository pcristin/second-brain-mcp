"""Bind provider settings, shared scheduler and legacy call hooks."""
from typing import Any
from .embedding_lineage import EmbeddingLineage
from .provider_scheduler import PROVIDER_CALL_SCHEDULER
from .provider_config import EmbeddingConfiguration, ProviderPolicy
from .provider_service import ProviderContext, ProviderService
from .reranking_service import RerankingContext, RerankingService
from .reranker import RerankResult


def configuration(vault):
    return EmbeddingConfiguration(vault.embedding_model, vault.embedding_dimensions, vault.openai_client)


def provider_service(vault):
    return ProviderService(ProviderContext(
        enabled=vault.openai_enabled, configured_client=vault.openai_client,
        model=vault._embedding_model, dimensions=vault._embedding_dimensions,
        schedule=PROVIDER_CALL_SCHEDULER.call, require_provider=vault._require_openai,
        client=vault._openai, retry=vault._embed_text_with_retry))


def reranking_service(vault):
    return RerankingService(RerankingContext(
        provider_enabled=vault.openai_enabled, client=vault._openai,
        enabled=vault._rerank_enabled, candidate_limit=vault._rerank_candidate_limit,
        models=vault._rerank_models, schedule=PROVIDER_CALL_SCHEDULER.call,
        call_fallback=vault._call_reranker_with_fallback, maybe_rerank=vault._maybe_rerank_results))

def _auto_embedding_mode(self) -> str:
    return ProviderPolicy.auto_mode()

def _auto_embedding_limit(self) -> int:
    return ProviderPolicy.auto_limit()

def _auto_embedding_sync_enabled() -> bool:
    return ProviderPolicy.auto_sync()

def _embedding_failure_record(chunk_id: str, rel_path: str, heading: str, exc: Exception) -> dict[str, Any]:
    return ProviderService.failure_record(chunk_id, rel_path, heading, exc)

def _embed_text_with_retry(self, client: Any, text: str, model: str, dimensions: int) -> list[float]:
    return provider_service(self).embed_text_with_retry(client, text, model, dimensions)

def _embed_text(self, client: Any | None, text: str, model: str, dimensions: int) -> list[float]:
    return provider_service(self).embed_text(client, text, model, dimensions)

def _maybe_rerank_results(self, query: str, ranked: list[dict[str, Any]], limit: int, timeout_seconds: float | None=None) -> list[dict[str, Any]]:
    return reranking_service(self).maybe_rerank(query, ranked, limit, timeout_seconds)

def _valid_rerank_scores(raw_scores: Any, allowed_paths: set[str]) -> dict[str, float]:
    return RerankingService.valid_scores(raw_scores, allowed_paths)

def _call_reranker_with_fallback(self, rerank: Any, query: str, payload_candidates: list[dict[str, Any]], allowed_paths: set[str], *, timeout_seconds: float | None=None) -> RerankResult:
    return reranking_service(self).call_with_fallback(rerank, query, payload_candidates, allowed_paths, timeout_seconds=timeout_seconds)

def _rerank_enabled() -> bool:
    return ProviderPolicy.rerank_enabled()

def _rerank_model() -> str:
    return ProviderPolicy.rerank_model()

def _rerank_fallback_model() -> str:
    return ProviderPolicy.rerank_fallback_model()

def _rerank_models(cls) -> list[str]:
    return ProviderPolicy.rerank_models(cls._rerank_model, cls._rerank_fallback_model)

def _rerank_candidate_limit() -> int:
    return ProviderPolicy.rerank_candidate_limit()

def _bounded_recall_seconds(name: str, default: float) -> float:
    return ProviderPolicy.bounded_seconds(name, default)

def _balanced_target_seconds(cls) -> float:
    return ProviderPolicy.balanced_target_seconds(cls._bounded_recall_seconds)

def _rerank_max_seconds(cls) -> float:
    return ProviderPolicy.rerank_max_seconds(cls._bounded_recall_seconds)

def _embed_recall_query(self, query: str, timeout_seconds: float) -> list[float]:
    return provider_service(self).embed_query(query, timeout_seconds)

def _rerank_recall_results(self, query: str, candidates: list[dict[str, Any]], limit: int, timeout_seconds: float) -> list[dict[str, Any]]:
    return reranking_service(self).rerank_recall(query, candidates, limit, timeout_seconds)

def _embedding_model(self) -> str:
    return configuration(self).model()

def _embedding_dimensions(self) -> int:
    return configuration(self).dimensions()

def _embedding_lineage(self) -> EmbeddingLineage:
    return configuration(self).lineage(self._embedding_model, self._embedding_dimensions)

def _require_openai(self) -> None:
    return provider_service(self).require()

def _openai(self) -> Any:
    return provider_service(self).client()
