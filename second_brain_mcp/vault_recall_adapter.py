"""Adapt remaining legacy Vault helpers only at the service boundary."""
from .recall_context import RecallContext, LocalRecallContext, RecallRankingContext
from .recall_local_signals import LocalRecallService
from .recall_ranker import RecallRankingService
from .semantic_vectors import cosine_scores
from .recall_semantic import SemanticRecallContext, SemanticRecallService
from .vault_recall import RecallService
from .vault_support import PAGE_TYPES
from .taxonomy_recall import TaxonomyRecallContext, TaxonomyRecallService


def recall_service(vault):
    lineage = vault._embedding_lineage()
    verification = vault.verification

    def verify_result(query, result, as_of, **constraints):
        from .read_verification import enabled
        if enabled(verification):
            from .read_verification_views import verified_recall
            return verified_recall(verification, query, result, as_of=as_of, **constraints)
        return result

    return RecallService(RecallContext(
        root=vault.root, database_path=vault._retrieval_db_path(),
        read_snapshot=vault._wiki_source_read_lock,
        ensure_recovered=vault._ensure_operations_recovered,
        embedding_model=vault._embedding_model(), embedding_dimensions=vault._embedding_dimensions(),
        provider=lineage.provider, space_id=lineage.space_id,
        gather_local=vault._gather_local_recall_signals,
        semantic_results=vault._semantic_results_for_embedding,
        embed_query=vault._embed_recall_query, rank_signals=vault._rank_recall_signals,
        rerank=vault._rerank_recall_results, verify_result=verify_result,
        rerank_candidate_cap=vault._rerank_candidate_limit(),
        target_seconds=vault._balanced_target_seconds(), rerank_max_seconds=vault._rerank_max_seconds()))


def local_recall_service(vault):
    taxonomy = TaxonomyRecallService(TaxonomyRecallContext(
        database_path=vault._retrieval_db_path(), ensure_fresh=vault._ensure_fresh_retrieval_index,
        is_fresh=vault._retrieval_index_is_fresh))
    return LocalRecallService(LocalRecallContext(
        validate_page_type=lambda value: vault._validate_enum(value, PAGE_TYPES, 'page_type'),
        ensure_fresh=vault._ensure_fresh_retrieval_index, rebuild_index=vault.rebuild_retrieval_index,
        search_wiki=vault.search_wiki, entity_search=vault._entity_search,
        strong_entity_results=vault._strong_entity_results, type_intent_results=vault._type_intent_results,
        graph_results=lambda *args, **kwargs: vault._memory_graph().recall_results(*args, **kwargs),
        list_recent=vault.list_recent, embedding_count=vault._chunk_embedding_count,
        openai_enabled=vault.openai_enabled, scoped_search=vault.search.search_scoped_wiki,
        taxonomy_search=taxonomy.search,
        eligible_paths=vault.search.eligible_recall_paths, search_eligible=vault.search.search_eligible_wiki))


def recall_ranking_service(vault):
    from .vault_storage_adapter import _page_metadata, metadata_service
    resolved = (metadata_service(vault).from_page
                if getattr(vault._page_metadata, '__func__', None) is _page_metadata else None)
    return RecallRankingService(RecallRankingContext(
        root=vault.root,
        safe_path=vault._safe_path, page_metadata=vault._page_metadata,
        candidate_metadata=vault._recall_candidate_metadata,
        empty_candidate=vault._empty_recall_candidate,
        historical_intent=vault._query_requests_historical_context,
        meta_intent=vault._query_requests_meta_context, is_meta=vault._is_meta_context_page,
        search_terms=vault._search_terms, lifecycle_rank=vault._apply_lifecycle_rank,
        status_rank=vault._apply_status_rank, resolved_page_metadata=resolved))


def semantic_recall_service(vault):
    lineage = vault._embedding_lineage()
    return SemanticRecallService(SemanticRecallContext(
        database_path=vault._retrieval_db_path(), ensure_fresh=vault._ensure_fresh_retrieval_index,
        ensure_schema=vault._ensure_retrieval_schema, model=vault._embedding_model(),
        dimensions=vault._embedding_dimensions(), provider=lineage.provider, space_id=lineage.space_id,
        decode_embedding=vault._embedding_from_blob, embedding_norm=vault._embedding_norm,
        similarity=vault._cosine_similarity, rank_results=vault._rank_semantic_results, score_batch=cosine_scores))


def _gather_local_recall_signals(self, request):
    from .vault_recall_adapter import local_recall_service
    return local_recall_service(self).gather(request)


def _rank_recall_signals(self, request, local_signals, semantic_results):
    return self.recall_ranking.rank(request, local_signals, semantic_results)


def _empty_recall_candidate(item):
    from .recall_ranker import empty_recall_candidate
    return empty_recall_candidate(item)


def _recall_candidate_metadata(self, rel_path):
    from .vault_recall_metadata import recall_candidate_metadata
    return recall_candidate_metadata(self, rel_path)


def _semantic_results_for_embedding(self, query_embedding, limit, *, query, refresh_index=True, category=None, tags=None, tag_match="and", page_types=(), scope=None, project_paths=None):
    from .vault_recall_adapter import semantic_recall_service
    from .taxonomy_filters import TaxonomyFilter
    from .filter_snapshot import FilteredWikiSnapshot
    selected = TaxonomyFilter.parse(category, tags, tag_match)
    snapshot = None
    if selected.active or project_paths is not None or ((scope or page_types) and not refresh_index):
        snapshot = FilteredWikiSnapshot.capture(self.verification, selected, page_types=page_types,
                                                scope=scope, project_paths=project_paths)
    return semantic_recall_service(self).search(query_embedding, limit, query=query, refresh_index=refresh_index,
        page_types=page_types if refresh_index else (), scope=scope if refresh_index else None, snapshot=snapshot)
