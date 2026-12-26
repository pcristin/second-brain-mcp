"""Bind search/ranking ports without passing Vault into those services."""
from typing import Any, Iterable
from .taxonomy_filters import TaxonomyFilter
from .filter_snapshot import FilteredWikiSnapshot
from .semantic_context import SemanticSearchContext, HybridSearchContext, SemanticRankingContext
from .semantic_search import SemanticSearchService, HybridSearchService
from .semantic_ranking import SemanticRankingService


def search_service(vault):
    return SemanticSearchService(SemanticSearchContext(
        database_path=vault._retrieval_db_path(), ensure_recovered=vault._ensure_operations_recovered,
        model=vault._embedding_model, dimensions=vault._embedding_dimensions,
        lineage=vault._embedding_lineage, require_provider=vault._require_openai,
        ensure_schema=vault._ensure_retrieval_schema, is_fresh=vault._retrieval_index_is_fresh,
        reindex=vault.reindex_embeddings, client=vault._openai, embed=vault._embed_text,
        norm=vault._embedding_norm, decode=vault._embedding_from_blob, cosine=vault._cosine_similarity,
        candidate_limit=vault._rerank_candidate_limit, rank=vault._rank_semantic_results,
        rerank=vault._maybe_rerank_results))


def hybrid_service(vault, snapshot=None, *, project_filtered=False):
    semantic = vault.semantic_search_wiki
    lexical = vault.search_wiki
    if project_filtered:
        def lexical(query, **constraints):
            with vault._wiki_source_read_lock() as generation:
                if generation != snapshot.generation:
                    return []
                return vault.search.search_eligible_wiki(query, sorted(snapshot.hashes))

    if snapshot:
        def semantic(query, limit, **constraints):
            return search_service(vault).search(query, limit, snapshot=snapshot)
    return HybridSearchService(HybridSearchContext(
        provider_enabled=vault.openai_enabled, lexical=lexical,
        entity=vault._entity_search, strong_entities=vault._strong_entity_results,
        type_intent=vault._type_intent_results, fusion=vault._reciprocal_rank_fusion,
        combine=vault._combined_ranked_results, rank=vault._rank_hybrid_results,
        semantic=semantic, candidate_limit=vault._rerank_candidate_limit,
        rerank=vault._maybe_rerank_results))


def ranking_service(vault):
    return SemanticRankingService(SemanticRankingContext(
        search_terms=vault._search_terms, page_metadata=vault._page_metadata,
        infer_page_type=vault._infer_page_type, status_rank=vault._apply_status_rank,
        metadata=vault._hybrid_result_metadata, is_artifact=vault._is_operational_artifact_page))

def semantic_search_wiki(self, query: str, limit: int=10, *, category=None, tags=None, tag_match="and", project=None) -> list[dict[str, Any]]:
    selected = TaxonomyFilter.parse(category, tags, tag_match)
    if not selected.active and project is None:
        return search_service(self).search(query, limit)
    snapshot = FilteredWikiSnapshot.capture(self.verification, selected, project=project)
    return search_service(self).search(query, limit, snapshot=snapshot)

def _rank_semantic_results(self, results: Iterable[dict[str, Any]], query: str, limit: int, *, metadata_by_path: dict[str, dict[str, Any]] | None=None) -> list[dict[str, Any]]:
    return ranking_service(self).rank_semantic(results, query, limit, metadata_by_path=metadata_by_path)

def hybrid_search_wiki(self, query: str, limit: int=10, *, category=None, tags=None, tag_match="and", project=None) -> dict[str, Any]:
    selected = TaxonomyFilter.parse(category, tags, tag_match)
    if not selected.active and project is None:
        return hybrid_service(self).search(query, limit)
    snapshot = FilteredWikiSnapshot.capture(self.verification, selected, project=project)
    service = hybrid_service(self, snapshot, project_filtered=project is not None)
    return service.search(query, limit, **selected.kwargs, snapshot=snapshot)

def _rank_hybrid_results(self, combined: dict[str, dict[str, Any]], query: str, limit: int) -> list[dict[str, Any]]:
    return ranking_service(self).rank_hybrid(combined, query, limit)

def _hybrid_result_metadata(self, item: dict[str, Any]) -> dict[str, Any]:
    return ranking_service(self).metadata(item)

def _is_operational_artifact_page(metadata: dict[str, Any]) -> bool:
    return SemanticRankingService.is_artifact(metadata)
