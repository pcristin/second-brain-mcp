"""Stable Vault facade composing explicit services without mixin inheritance."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .vault_support import *
from . import vault_health_adapter as health_adapter
from . import vault_provider_adapter as provider_adapter
from . import vault_embedding_adapter as embedding_adapter
from . import vault_semantic_adapter as semantic_adapter
from . import vault_answer_adapter as answer_adapter
from . import vault_capture_adapter as capture_adapter
from . import vault_review_adapter as review_adapter
from . import vault_search_adapter as search_adapter
from . import vault_schema_adapter as schema_adapter
from . import vault_ranking_adapter as ranking_adapter
from . import vault_recall_adapter as recall_adapter
from . import vault_storage_adapter as storage_adapter
from . import vault_capture_helpers_adapter as capture_helpers_adapter
from . import vault_connector_adapter as connector_adapter
from . import vault_mutation_adapter as mutation_adapter
from .vault_briefing import BriefingService
from .vault_gardener import GardeningService
from .vault_connections import ConnectionService
from .vault_projects import ProjectService
from .vault_triage import TriageReadService
from .mutation_coordinator import MutationCoordinator
from .vault_workflow import WorkflowService


@dataclass(frozen=True)
class Vault:
    root: Path
    write_enabled: bool = False
    openai_enabled: bool = False
    openai_client: Any | None = None
    embedding_model: str | None = None
    embedding_dimensions: int | None = None
    triage_config: Any | None = None
    typesafe_client: Any | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "root", self.root.resolve())
        object.__setattr__(self, "mutations", MutationCoordinator(self.root))
        if self.triage_config is None:
            from .triage_config import TriageConfig
            object.__setattr__(self, "triage_config", TriageConfig.from_environment())
        object.__setattr__(self, "triage", TriageReadService(self.root, self.triage_config))
        self.mutations.ensure_recovered()

    recall = property(recall_adapter.recall_service)
    recall_ranking = property(recall_adapter.recall_ranking_service)
    def recall_context(self, query: str, page_types: list[str] | None = None,
                       limit: int = 10, include_recent: bool = True, mode: str = 'fast',
                       include_semantic: bool = True, include_derived_signals: bool = True,
                       refresh_index: bool = True, deadline_seconds: float = 8.0,
                       scope: str | None = None, as_of: str | None = None,
                       category=None, tags=None, tag_match="and", agent_view="", project: str | None = None) -> dict[str, Any]:
        from .taxonomy_filters import TaxonomyFilter
        return self.recall.recall_context(
            query, page_types, limit, include_recent, mode, include_semantic,
            include_derived_signals, refresh_index, deadline_seconds, scope, as_of,
            agent_view=agent_view, project=project, **TaxonomyFilter.parse(category, tags, tag_match).kwargs)
    _gather_local_recall_signals = recall_adapter._gather_local_recall_signals
    _rank_recall_signals = recall_adapter._rank_recall_signals
    _empty_recall_candidate = staticmethod(recall_adapter._empty_recall_candidate)
    _recall_candidate_metadata = recall_adapter._recall_candidate_metadata
    _semantic_results_for_embedding = recall_adapter._semantic_results_for_embedding
    _mutation_thread_lock = property(mutation_adapter.thread_lock, mutation_adapter.set_thread_lock)
    _mutation_local = property(mutation_adapter.thread_local)
    def preview_triage(self, scope='', limit=5, cursor='', review_id=''):
        return self.triage.preview_triage(scope, limit, cursor, review_id)
    def triage_status(self, job_id=''):
        return self.triage.triage_status(job_id)

    def apply_triage(self, proposal_ids, operation_id, review_id=''):
        from .triage_apply import apply_triage_proposals
        return apply_triage_proposals(self, proposal_ids, operation_id, mode='reviewed', review_id=review_id)

    @property
    def verification(self):
        from .verification_context import VerificationContext
        return VerificationContext.from_source(self)

    @property
    def briefing(self):
        # Bind at the call boundary so subclass/test hooks remain observable.
        return BriefingService(root=self.root, verification=self.verification,
                               safe_path=self._safe_path, list_reviews=self.list_reviews)

    @property
    def projects(self):
        from .mutation_embedding_refresh import refresh_after_committed_mutation
        return ProjectService(root=self.root, read_snapshot=self._wiki_source_read_lock,
                              require_write=self._require_write,
                              after_commit=lambda: refresh_after_committed_mutation(self))

    def _briefing_documents(self):
        return self.briefing.documents()

    @staticmethod
    def _briefing_candidate(source):
        return BriefingService.candidate(source)

    def _briefing_review_pages(self, expected_generation):
        return self.briefing.review_pages(expected_generation)

    def project_briefing(self, project: str, since: str = '', as_of: str = '', limit: int = 10) -> dict[str, Any]:
        return self.briefing.project_briefing(project, since, as_of, limit,
                                             review_snapshot_hook=self._briefing_review_pages)

    def list_projects(self, query='', limit=20, cursor='') -> dict:
        return self.projects.list_projects(query, limit, cursor)

    def register_project(self, *, name: str, operation_id: str, expected_hashes: dict,
                         description='', aliases=None, definition_paths=None, scope='',
                         project_id='', status='active') -> dict:
        return self.projects.register_project(
            name=name, operation_id=operation_id, expected_hashes=expected_hashes,
            description=description, aliases=aliases, definition_paths=definition_paths,
            scope=scope, project_id=project_id, status=status)

    @property
    def workflow(self):
        return WorkflowService(self.verification)

    def assess_novelty(self, source_path, comparison_paths):
        return self.workflow.assess_novelty(source_path, comparison_paths)

    def verify_consolidation(self, source_paths, draft_text):
        return self.workflow.verify_consolidation(source_paths, draft_text)

    def resolve_entity(self, mention, context, candidate_paths):
        return self.workflow.resolve_entity(mention, context, candidate_paths)

    @property
    def connections(self):
        from .file_rollback import reject_symlink_path
        return ConnectionService(
            root=self.root, read_snapshot=self._wiki_source_read_lock,
            safe_path=lambda path: reject_symlink_path(self.root, path),
            is_active_canonical_page=self._is_active_canonical_page)

    def connect_source_to_projects(self, source_path: str,
                                   project_paths: list[str] | None = None,
                                   limit: int = 5) -> dict[str, Any]:
        return self.connections.connect_source_to_projects(source_path, project_paths, limit)

    @property
    def gardening(self):
        from .consolidation_guard import check_proposal
        from .gardening_context import GardeningMutationContext
        from .mutation_embedding_refresh import refresh_after_committed_mutation
        mutation = GardeningMutationContext(
            root=self.root, require_write=self._require_write,
            borrow_transaction=self.mutations.borrow_canonical_transaction,
            snapshot=self._garden_snapshot,
            check_proposal=lambda proposal: check_proposal(self, proposal),
            after_commit=lambda: refresh_after_committed_mutation(self))
        return GardeningService(
            root=self.root, read_snapshot=self._wiki_source_read_lock,
            mutation_lock=self._mutation_lock, safe_path=self._safe_path,
            list_reviews=self.list_reviews, mutation=mutation)

    def garden_memory(self, scope: str = "", limit: int = 5,
                      cursor: str = "") -> dict[str, Any]:
        return self.gardening.garden_memory(scope, limit, cursor,
                                             snapshot_hook=self._garden_snapshot)

    def apply_gardening(self, *, proposals: list[dict[str, Any]],
                        operation_id: str) -> dict[str, Any]:
        return self.gardening.apply_gardening(proposals=proposals, operation_id=operation_id)

    def _garden_snapshot(self, scope: str) -> dict[str, Any]:
        return self.gardening._garden_snapshot(scope, review_page_hook=self._garden_review_page)

    def _garden_review_page(self, cursor: str, *, include_raw: bool):
        return self.gardening._garden_review_page(cursor, include_raw=include_raw)

    _garden_snapshot_hash = staticmethod(GardeningService._garden_snapshot_hash)
    _garden_proposal_page = staticmethod(GardeningService._garden_proposal_page)
    _encode_garden_cursor = staticmethod(GardeningService._encode_garden_cursor)
    _decode_garden_cursor = staticmethod(GardeningService._decode_garden_cursor)
    search = property(search_adapter.search_service)

    @property
    def index_management(self):
        from .vault_index_adapter import index_management_service
        return index_management_service(self)

    embedding_storage = property(embedding_adapter.storage_service)
    lifecycle = property(search_adapter.lifecycle_service)

    def _embedding_cache_path(self) -> Path:
        return self.root / EMBEDDING_CACHE_REL

    def _retrieval_db_path(self) -> Path:
        return self.root / RETRIEVAL_DB_REL

    def _memory_graph(self) -> MemoryGraph:
        return MemoryGraph(self.root, self._retrieval_db_path())

    def _memory_lifecycle(self) -> MemoryLifecycle:
        return MemoryLifecycle(self.root, self._retrieval_db_path())

    def consolidate_memories(
        self,
        source_paths: list[str],
        *,
        title: str,
        page_type: str = "concept",
        content: str = "",
        privacy: str = "personal",
        confidence: str = "medium",
    ) -> dict[str, Any]:
        from .legacy_consolidation import consolidate
        return consolidate(self, source_paths, title=title, page_type=page_type,
                           content=content, privacy=privacy, confidence=confidence)

    read_page = search_adapter.read_page
    read_page_snapshot = search_adapter.read_page_snapshot
    _searchable_markdown_pages = search_adapter._searchable_markdown_pages
    _source_markdown_pages = search_adapter._source_markdown_pages
    search_wiki = search_adapter.search_wiki
    search_sources = search_adapter.search_sources
    _search_markdown_pages = search_adapter._search_markdown_pages
    query_memory_graph = search_adapter.query_memory_graph
    _search_wiki_fts = search_adapter._search_wiki_fts
    _expanded_chunk_snippet = staticmethod(search_adapter._expanded_chunk_snippet)
    list_recent = search_adapter.list_recent
    _list_recent_snapshot = search_adapter._list_recent_snapshot

    def memory_lifecycle_status(self) -> dict[str, Any]:
        return self.lifecycle.memory_lifecycle_status()

    def retract_memory(self, path: str, *, reason: str) -> dict[str, Any]:
        return self.lifecycle.retract_memory(path, reason=reason)

    def restore_memory(self, path: str, *, reason: str) -> dict[str, Any]:
        return self.lifecycle.restore_memory(path, reason=reason)

    def forget_memory(
        self,
        path: str,
        *,
        reason: str,
        confirmation_digest: str = "",
        allow_protected: bool = False,
    ) -> dict[str, Any]:
        return self.lifecycle.forget_memory(path, reason=reason, confirmation_digest=confirmation_digest, allow_protected=allow_protected)

    def _remove_index_links(self, path: str, title: str) -> list[str]:
        return self.lifecycle._remove_index_links(path, title)

    def rebuild_retrieval_index(
        self,
        *,
        page_hashes: dict[str, str] | None = None,
        page_texts: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return self.index_management.rebuild(page_hashes=page_hashes, page_texts=page_texts)

    def _rebuild_retrieval_index(
        self,
        *,
        page_hashes: dict[str, str],
        page_texts: dict[str, str],
        generation: int,
    ) -> dict[str, Any]:
        from .vault_index_adapter import index_rebuild_service
        return index_rebuild_service(self).rebuild_snapshot(page_hashes=page_hashes, page_texts=page_texts, generation=generation)

    def _refresh_changed_retrieval_pages(
        self,
        changed_paths: set[str],
        page_hashes: dict[str, str],
        page_texts: dict[str, str],
        fingerprint: str,
        old_generation: int,
    ) -> dict[str, Any]:
        return self.index_management.refresh_changed(changed_paths, page_hashes, page_texts, fingerprint, old_generation)

    def _retrieval_index_generation(self) -> int:
        return self.index_management.generation()

    _chunk_embedding_count = embedding_adapter._chunk_embedding_count
    _valid_chunk_embedding_count = embedding_adapter._valid_chunk_embedding_count
    _load_embedding_cache = embedding_adapter._load_embedding_cache
    _write_embedding_cache = embedding_adapter._write_embedding_cache
    _embedding_to_blob = staticmethod(embedding_adapter._embedding_to_blob)
    _embedding_from_blob = staticmethod(embedding_adapter._embedding_from_blob)
    _ensure_embedding_schema = staticmethod(embedding_adapter._ensure_embedding_schema)
    _create_embedding_schema = staticmethod(embedding_adapter._create_embedding_schema)

    # Explicit compatibility bindings; schema/chunk services do not inherit Vault.
    _ensure_retrieval_schema = staticmethod(schema_adapter._ensure_retrieval_schema)
    _ensure_chunk_embedding_schema = staticmethod(schema_adapter._ensure_chunk_embedding_schema)
    _create_chunk_embedding_schema = staticmethod(schema_adapter._create_chunk_embedding_schema)
    audit_tool_call = schema_adapter.audit_tool_call
    _audit_paths = staticmethod(schema_adapter._audit_paths)
    _wiki_embedding_pages = schema_adapter._wiki_embedding_pages
    _raw_source_embedding_pages = schema_adapter._raw_source_embedding_pages
    _retrieval_embedding_pages = schema_adapter._retrieval_embedding_pages
    _wiki_retrieval_chunks = schema_adapter._wiki_retrieval_chunks
    _append_retrieval_chunks = classmethod(schema_adapter._append_retrieval_chunks)
    _split_retrieval_chunk_text = classmethod(schema_adapter._split_retrieval_chunk_text)
    _retrieval_chunk_within_bounds = classmethod(schema_adapter._retrieval_chunk_within_bounds)
    _estimated_embedding_token_count = staticmethod(schema_adapter._estimated_embedding_token_count)
    _split_long_retrieval_paragraph = classmethod(schema_adapter._split_long_retrieval_paragraph)
    _clean_retrieval_chunk_text = staticmethod(schema_adapter._clean_retrieval_chunk_text)
    _build_retrieval_chunk = staticmethod(schema_adapter._build_retrieval_chunk)

    # Embedding admission, queue storage and provider batch orchestration.
    _supersede_obsolete_embedding_jobs = staticmethod(embedding_adapter._supersede_obsolete_embedding_jobs)
    _embedding_queue_status = embedding_adapter._embedding_queue_status
    reindex_pending_embeddings = embedding_adapter.reindex_pending_embeddings
    _maybe_auto_reindex_embeddings = embedding_adapter._maybe_auto_reindex_embeddings
    drain_embedding_queue = embedding_adapter.drain_embedding_queue
    reindex_embeddings = embedding_adapter.reindex_embeddings

    # Health observations, provider calls and semantic integration use explicit ports.
    _auto_embedding_mode = provider_adapter._auto_embedding_mode
    _auto_embedding_limit = provider_adapter._auto_embedding_limit
    _auto_embedding_sync_enabled = staticmethod(provider_adapter._auto_embedding_sync_enabled)
    _auto_reindex_disabled_reason = staticmethod(health_adapter._auto_reindex_disabled_reason)
    _embedding_worker_status = health_adapter._embedding_worker_status
    _embedding_worker_summary = staticmethod(health_adapter._embedding_worker_summary)
    _systemctl_state = staticmethod(health_adapter._systemctl_state)
    _embedding_coverage = health_adapter._embedding_coverage
    embedding_status = health_adapter.embedding_status
    metrics_status = health_adapter.metrics_status
    health_status = health_adapter.health_status
    _backup_health_status = health_adapter._backup_health_status
    _backup_dir = health_adapter._backup_dir
    _backup_manifest = staticmethod(health_adapter._backup_manifest)
    _retrieval_health_status = health_adapter._retrieval_health_status
    _recent_operational_errors = staticmethod(health_adapter._recent_operational_errors)
    _embedding_failure_record = staticmethod(provider_adapter._embedding_failure_record)
    _embed_text_with_retry = provider_adapter._embed_text_with_retry
    _embed_text = provider_adapter._embed_text
    _pending_embedding_count = embedding_adapter._pending_embedding_count
    _enqueue_embedding_job = embedding_adapter._enqueue_embedding_job
    semantic_search_wiki = semantic_adapter.semantic_search_wiki
    _rank_semantic_results = semantic_adapter._rank_semantic_results
    _maybe_rerank_results = provider_adapter._maybe_rerank_results
    _valid_rerank_scores = staticmethod(provider_adapter._valid_rerank_scores)
    _call_reranker_with_fallback = provider_adapter._call_reranker_with_fallback
    _rerank_enabled = staticmethod(provider_adapter._rerank_enabled)
    _rerank_model = staticmethod(provider_adapter._rerank_model)
    _rerank_fallback_model = staticmethod(provider_adapter._rerank_fallback_model)
    _rerank_models = classmethod(provider_adapter._rerank_models)
    _rerank_candidate_limit = staticmethod(provider_adapter._rerank_candidate_limit)
    _bounded_recall_seconds = staticmethod(provider_adapter._bounded_recall_seconds)
    _balanced_target_seconds = classmethod(provider_adapter._balanced_target_seconds)
    _rerank_max_seconds = classmethod(provider_adapter._rerank_max_seconds)
    hybrid_search_wiki = semantic_adapter.hybrid_search_wiki
    _rank_hybrid_results = semantic_adapter._rank_hybrid_results
    _hybrid_result_metadata = semantic_adapter._hybrid_result_metadata
    _is_operational_artifact_page = staticmethod(semantic_adapter._is_operational_artifact_page)
    _embed_recall_query = provider_adapter._embed_recall_query
    _rerank_recall_results = provider_adapter._rerank_recall_results
    _embedding_model = provider_adapter._embedding_model
    _embedding_dimensions = provider_adapter._embedding_dimensions
    _embedding_lineage = provider_adapter._embedding_lineage
    _require_openai = provider_adapter._require_openai
    _openai = provider_adapter._openai

    # Filesystem primitives and content-bound mutation orchestration.
    _append_log = storage_adapter._append_log
    _update_indexes = storage_adapter._update_indexes
    _append_index_link = storage_adapter._append_index_link
    _wikilink_for = staticmethod(storage_adapter._wikilink_for)
    _git_commit = storage_adapter._git_commit
    _git_commit_without_triage = storage_adapter._git_commit_without_triage
    _title = staticmethod(storage_adapter._title)
    _frontmatter = staticmethod(storage_adapter._frontmatter)
    _yaml_scalar = staticmethod(storage_adapter._yaml_scalar)
    _yaml_unquote = staticmethod(storage_adapter._yaml_unquote)
    _page_metadata = storage_adapter._page_metadata
    _chunk_fts_text = staticmethod(storage_adapter._chunk_fts_text)
    _apply_lifecycle_rank = storage_adapter._apply_lifecycle_rank
    _apply_status_rank = storage_adapter._apply_status_rank
    _has_lifecycle_metadata = staticmethod(storage_adapter._has_lifecycle_metadata)
    _query_requests_historical_context = staticmethod(storage_adapter._query_requests_historical_context)
    _query_requests_status_context = staticmethod(storage_adapter._query_requests_status_context)
    _lifecycle_state = classmethod(storage_adapter._lifecycle_state)
    _parse_lifecycle_date = staticmethod(storage_adapter._parse_lifecycle_date)
    _infer_page_type = staticmethod(storage_adapter._infer_page_type)
    _parse_date_prefix = staticmethod(storage_adapter._parse_date_prefix)
    _wikilink_targets = storage_adapter._wikilink_targets
    _link_key = staticmethod(storage_adapter._link_key)
    _find_review_block = storage_adapter._find_review_block
    _review_heading_title = staticmethod(storage_adapter._review_heading_title)
    _review_block_content = staticmethod(storage_adapter._review_block_content)
    _review_provenance = staticmethod(storage_adapter._review_provenance)
    _read_optional = storage_adapter._read_optional
    _safe_path = storage_adapter._safe_path
    _require_write = storage_adapter._require_write
    undo_memory_operation = mutation_adapter.undo_memory_operation
    update_memory = mutation_adapter.update_memory
    _read_wiki_source_generation = mutation_adapter._read_wiki_source_generation
    _increment_wiki_source_generation = mutation_adapter._increment_wiki_source_generation
    _wiki_source_exclusive_lock = mutation_adapter._wiki_source_exclusive_lock
    _recover_pending_memory_operations_under_lock = mutation_adapter._recover_pending_memory_operations_under_lock
    _wiki_source_read_lock = mutation_adapter._wiki_source_read_lock
    _canonical_mutation_lock = mutation_adapter._canonical_mutation_lock
    _mutation_lock = mutation_adapter._mutation_lock

    # Capture and review services, with explicit compatibility hooks.
    draft_concepts_from_source = capture_adapter.draft_concepts_from_source
    capture_memory = capture_adapter.capture_memory
    save_memory = capture_adapter.save_memory
    _clean_metadata_value = staticmethod(capture_adapter._clean_metadata_value)
    ingest_source = capture_adapter.ingest_source
    _ensure_operations_recovered = review_adapter._ensure_operations_recovered
    _append_review_entry = review_adapter._append_review_entry
    append_review = review_adapter.append_review
    resolve_review = review_adapter.resolve_review
    promote_review_to_memory = review_adapter.promote_review_to_memory
    lint_vault = review_adapter.lint_vault
    _lint_vault_snapshot = review_adapter._lint_vault_snapshot
    _source_has_reference = staticmethod(review_adapter._source_has_reference)
    list_reviews = review_adapter.list_reviews
    _draft_memory_with_retry = capture_helpers_adapter._draft_memory_with_retry
    _normalize_memory_draft = capture_helpers_adapter._normalize_memory_draft
    _memory_body = staticmethod(capture_helpers_adapter._memory_body)
    _capture_routing_reasons = capture_helpers_adapter._capture_routing_reasons
    _route_capture_to_review = capture_helpers_adapter._route_capture_to_review
    _capture_review_content = staticmethod(capture_helpers_adapter._capture_review_content)
    _contradiction_candidates = capture_helpers_adapter._contradiction_candidates
    _is_active_canonical_page = staticmethod(capture_helpers_adapter._is_active_canonical_page)
    _claims_from_text = staticmethod(capture_helpers_adapter._claims_from_text)
    _normalize_claim_relation = staticmethod(capture_helpers_adapter._normalize_claim_relation)
    _normalize_claim_part = staticmethod(capture_helpers_adapter._normalize_claim_part)
    _claim_values_conflict = staticmethod(capture_helpers_adapter._claim_values_conflict)
    _normalize_status = capture_helpers_adapter._normalize_status
    _normalize_confidence = capture_helpers_adapter._normalize_confidence
    _append_memory_update = capture_helpers_adapter._append_memory_update
    _duplicate_candidates = capture_helpers_adapter._duplicate_candidates
    _route_concept_drafts = capture_helpers_adapter._route_concept_drafts
    _extract_facts = staticmethod(capture_helpers_adapter._extract_facts)
    _clean_title = staticmethod(capture_helpers_adapter._clean_title)
    _clean_content = staticmethod(capture_helpers_adapter._clean_content)
    _clean_capture_content = staticmethod(capture_helpers_adapter._clean_capture_content)
    _redact_sensitive_text = staticmethod(capture_helpers_adapter._redact_sensitive_text)
    _validate_enum = staticmethod(capture_helpers_adapter._validate_enum)
    _clean_sources = staticmethod(capture_helpers_adapter._clean_sources)
    _slugify = staticmethod(capture_helpers_adapter._slugify)
    _available_path = staticmethod(capture_helpers_adapter._available_path)

    # answer service compatibility.
    verify_answer = answer_adapter.verify_answer
    answer_context = answer_adapter.answer_context
    _has_answer_support = staticmethod(answer_adapter._has_answer_support)
    _answer_citation = answer_adapter._answer_citation
    _answer_relevance_score = classmethod(answer_adapter._answer_relevance_score)
    _answer_page_evidence = answer_adapter._answer_page_evidence
    _is_answer_qualifier_sentence = staticmethod(answer_adapter._is_answer_qualifier_sentence)
    _clean_answer_page_text = classmethod(answer_adapter._clean_answer_page_text)
    _clean_answer_evidence = staticmethod(answer_adapter._clean_answer_evidence)
    _bound_answer_evidence = staticmethod(answer_adapter._bound_answer_evidence)
    _weak_answer_candidate_paths = answer_adapter._weak_answer_candidate_paths
    _synthesize_answer_from_citations = classmethod(answer_adapter._synthesize_answer_from_citations)
    _evidence_sentences = staticmethod(answer_adapter._evidence_sentences)
    _is_answer_control_instruction_sentence = staticmethod(answer_adapter._is_answer_control_instruction_sentence)

    # ranking service compatibility.
    _embedding_cache_key = staticmethod(ranking_adapter._embedding_cache_key)
    _cosine_similarity = staticmethod(ranking_adapter._cosine_similarity)
    _embedding_norm = staticmethod(ranking_adapter._embedding_norm)
    _reciprocal_rank_fusion = staticmethod(ranking_adapter._reciprocal_rank_fusion)
    _search_terms = staticmethod(ranking_adapter._search_terms)
    _query_requests_meta_context = classmethod(ranking_adapter._query_requests_meta_context)
    _is_meta_context_page = staticmethod(ranking_adapter._is_meta_context_page)
    _fts_query = classmethod(ranking_adapter._fts_query)
    _wiki_page_hashes = ranking_adapter._wiki_page_hashes
    _wiki_fingerprint = ranking_adapter._wiki_fingerprint
    _retrieval_index_is_fresh = ranking_adapter._retrieval_index_is_fresh
    _retrieval_index_is_fresh_locked = ranking_adapter._retrieval_index_is_fresh_locked
    _ensure_fresh_retrieval_index = ranking_adapter._ensure_fresh_retrieval_index
    _combined_ranked_results = staticmethod(ranking_adapter._combined_ranked_results)
    _entity_id = staticmethod(ranking_adapter._entity_id)
    _extract_entities = staticmethod(ranking_adapter._extract_entities)
    _entity_search = ranking_adapter._entity_search
    _strong_entity_results = staticmethod(ranking_adapter._strong_entity_results)
    _type_intent_results = ranking_adapter._type_intent_results
    _strip_frontmatter = staticmethod(ranking_adapter._strip_frontmatter)
    _first_snippet = staticmethod(ranking_adapter._first_snippet)

    # Connector event workflows and private-safe status.
    ingest_connector_event = connector_adapter.ingest_connector_event
    connector_event_status = connector_adapter.connector_event_status
    replay_connector_event = connector_adapter.replay_connector_event
    _find_connector_quarantine = connector_adapter._find_connector_quarantine
    _replay_result = staticmethod(connector_adapter._replay_result)
    _quarantine_connector_event = connector_adapter._quarantine_connector_event
    _connector_event_result = staticmethod(connector_adapter._connector_event_result)
