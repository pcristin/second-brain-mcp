"""Request-scoped recall orchestration with explicit retrieval dependencies."""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, replace
import time
from typing import Any

from .capture_write_intent import another_capture_preparing
from .taxonomy_filters import TaxonomyFilter
from .query_cache import QueryEmbeddingCache
from .memory_capture import PAGE_TYPES
from .memory_validation import validate_enum
from .project_catalog import resolve_recall_project
from .recall_context import RecallContext
from .recall_service import RecallPorts, recall_context as coordinate_recall_context
from .recall_request import RecallRequest
from .recall_projection import focus_recommendations
from . import recall_enrichment
from .vault_refresh import RecallRefreshMemo, bind_recall_refresh
from .recall_generation import RequestRerankMemo, RecallSourceGeneration, finalize_pinned_response, mark_generation_changed, rank_pinned_signals
from .recall_diagnostics import record_recall_diagnostic, measure_local_recall_step


@dataclass(frozen=True)
class RecallService:
    context: RecallContext

    def recall_context(
        self,
        query: str,
        page_types: list[str] | None = None,
        limit: int = 10,
        include_recent: bool = True,
        mode: str = "fast",
        include_semantic: bool = True,
        include_derived_signals: bool = True,
        refresh_index: bool = True,
        deadline_seconds: float = 8.0,
        scope: str | None = None,
        as_of: str | None = None,
        category=None, tags=None, tag_match="and",
        agent_view="",
        project: str | None = None,
    ) -> dict[str, Any]:
        wall_started = time.monotonic()
        selected = TaxonomyFilter.parse(category, tags, tag_match)
        with measure_local_recall_step("source_lock"):
            self.context.ensure_recovered()
        request = RecallRequest(
            query=query,
            page_types=tuple(validate_enum(kind, PAGE_TYPES, "page_type") for kind in page_types or ()),
            limit=limit,
            include_recent=include_recent,
            mode=mode,
            include_semantic=include_semantic,
            include_derived_signals=include_derived_signals,
            refresh_index=refresh_index,
            scope=scope,
            as_of=as_of, agent_view=agent_view, **selected.kwargs,
        )
        balanced = str(mode).strip().lower() == "balanced"
        memo = RequestRerankMemo() if balanced else None
        with ExitStack() as initial_snapshot:
            # Fast mode uses only local ranking, cached embeddings, and cache-only
            # source verification. A preparing writer may publish after attribution.
            if str(mode or "fast").strip().lower() == "fast" and another_capture_preparing(self.context.root):
                with measure_local_recall_step("source_lock"):
                    initial_snapshot.enter_context(self.context.read_snapshot())
                record_recall_diagnostic("capture_overlap_snapshot")
            result, checked_verdict = self._read_once(
                request, selected, deadline_seconds, self.context.target_seconds, memo, project,
            )
        elapsed = time.monotonic() - wall_started
        if ((checked_verdict and not balanced) or not refresh_index or elapsed >= deadline_seconds
                or result.get("degraded_reasons") != ["source_generation_changed"]):
            result["stage_timings_ms"]["total"] = int((time.monotonic() - wall_started) * 1000)
            return result

        # Both modes rebuild all generation-bound projections once. A fast read
        # that lost a checked source verdict keeps its explicit invalidation.
        try:
            with ExitStack() as retry_snapshot:
                if not balanced:
                    # Fast retry is entirely local, including cache-only verification.
                    # Pin through attribution so a queued second writer cannot
                    # invalidate the only remaining attempt between its stages.
                    lock_started = time.monotonic()
                    retry_snapshot.enter_context(self.context.read_snapshot())
                    record_recall_diagnostic("local_step", step="source_lock",
                                             duration_ms=(time.monotonic() - lock_started) * 1000)
                    elapsed = time.monotonic() - wall_started
                    if elapsed >= deadline_seconds:
                        raise TimeoutError("fast retry snapshot exceeded deadline")
                fresh, _ = self._read_once(
                    request, selected, deadline_seconds - elapsed,
                    max(0.0, self.context.target_seconds - elapsed), memo, project,
                )
        except TimeoutError:
            result["stage_timings_ms"]["total"] = int((time.monotonic() - wall_started) * 1000)
            return result
        for key, duration in result["stage_timings_ms"].items():
            fresh["stage_timings_ms"][key] = fresh["stage_timings_ms"].get(key, 0) + duration
        fresh["stage_timings_ms"]["total"] = int((time.monotonic() - wall_started) * 1000)
        fresh["rerank_attempts"] += result["rerank_attempts"]
        return fresh

    def _read_once(self, request, selected, deadline_seconds, target_seconds, rerank_memo, project):
        query, scope, as_of = request.query, request.scope, request.as_of
        limit, refresh_index = request.limit, request.refresh_index
        query_cache = QueryEmbeddingCache(self.context.database_path, taxonomy_identity=selected.identity)
        discovery_constraints = dict(selected.kwargs)
        if request.page_types:
            discovery_constraints["page_types"] = request.page_types

        refresh_memo = RecallRefreshMemo(self.context.root.as_posix(), include_recent=request.include_recent)
        source_generation = RecallSourceGeneration()
        if project is not None:
            # Bind the parent and its members to this attempt, including balanced retries.
            lookup_started = time.monotonic()
            with self.context.read_snapshot() as generation:
                source_generation.observe(generation)
                pid, paths = resolve_recall_project(self.context.root, project)
            elapsed = time.monotonic() - lookup_started
            deadline_seconds = max(0.0, deadline_seconds - elapsed)
            target_seconds = max(0.0, target_seconds - elapsed)
            request = replace(request, project_id=pid, project_paths=paths)
            discovery_constraints["project_paths"] = paths

        def with_refresh_memo(callback, *args, **kwargs):
            with bind_recall_refresh(refresh_memo):
                return callback(*args, **kwargs)

        def gather_local_snapshot(recall_request):
            lock_started = time.monotonic()
            with self.context.read_snapshot() as generation:
                record_recall_diagnostic(
                    "local_step", step="source_lock",
                    duration_ms=(time.monotonic() - lock_started) * 1000,
                )
                source_generation.observe(generation)
                return with_refresh_memo(self.context.gather_local, recall_request)

        def gather_semantic_snapshot(embedding, semantic_limit):
            with self.context.read_snapshot() as generation:
                if not source_generation.observe(generation, "semantic"):
                    return []
                return with_refresh_memo(
                    self.context.semantic_results,
                    embedding,
                    semantic_limit,
                    query=str(query or "").strip(),
                    refresh_index=refresh_index, **({"scope": scope} if scope else {}), **discovery_constraints,
                )

        def rank(requested, local, semantic):
            return rank_pinned_signals(self.context, source_generation, requested, local,
                                       semantic, with_refresh_memo)

        def rank_with_local_search(requested, local, semantic):
            if requested.agent_view and not semantic:
                # Recheck the generation before ranking and verifying the original query.
                hints = recall_enrichment.discover(
                    self.context.root, refresh_memo, requested, gather_local_snapshot, rank
                )
                if hints:
                    local = dict(local, local_hints=hints, local_hashes=refresh_memo.page_hashes)
            return rank(requested, local, semantic)

        ports = RecallPorts(
            embedding_model=self.context.embedding_model,
            embedding_dimensions=self.context.embedding_dimensions,
            gather_local=gather_local_snapshot,
            cache_get=lambda query_text, model, dimensions: query_cache.get(
                query_text,
                model,
                dimensions,
                provider=self.context.provider,
                space_id=self.context.space_id,
            ),
            cache_put=lambda query_text, model, dimensions, embedding: query_cache.put(
                query_text,
                model,
                dimensions,
                embedding,
                provider=self.context.provider,
                space_id=self.context.space_id,
            ),
            embed_query=self.context.embed_query,
            semantic_results=gather_semantic_snapshot,
            rank_signals=rank_with_local_search,
            rerank=self.context.rerank,
            rerank_candidate_cap=self.context.rerank_candidate_cap,
            finalize_response=lambda result: finalize_pinned_response(
                self.context,
                source_generation,
                result,
            ),
        )
        result = coordinate_recall_context(
            request,
            ports,
            deadline_seconds=deadline_seconds,
            target_latency_seconds=target_seconds,
            rerank_memo=rerank_memo,
            rerank_max_seconds=self.context.rerank_max_seconds,
        )
        stages = result.setdefault('stage_timings_ms', {})
        stages['core'] = stages.get('total', 0)
        verify_started = time.monotonic()
        if str(query or '').strip():
            result = self.context.verify_result(query, result, as_of or '',
                                                **({'selected': selected} if selected.active else {}))
        verification = result.get('verification', {})
        checked_verdict = bool(verification) and verification.get('status') not in {
            'unchecked', 'pending', 'disabled', 'unavailable',
        }
        stages['verification'] = int((time.monotonic() - verify_started) * 1000)
        result = finalize_pinned_response(self.context, source_generation, result)
        focus_recommendations(result)
        if request.project_paths is not None:
            # Raw captures and imported sources have no registered wiki membership.
            for key in ("attributed_context", "attributed_source"):
                result[key + "_status"] = {"returned": 0, "discovery_complete": False,
                                           "warnings": ["project_wiki_only"]}
            result["attributed_context"] = []
            result["attributed_source_context"] = []
            return result, checked_verdict
        # Original reports never enter ranking, verification, or answer evidence.
        from .attributed_capture_recall import attributed_capture_context
        attribution_started = time.monotonic()
        with self.context.read_snapshot() as generation:
            if source_generation.observe(generation, "attribution") and 'source_generation_changed' not in result.get('missing_signals', []):
                if request.agent_view == "compact" and refresh_memo.result and recall_enrichment.eligible(request):
                    recall_enrichment.supplement(self.context.root, result, refresh_memo.page_hashes)
                capture_started = time.monotonic()
                reports, coverage = attributed_capture_context(
                    self.context.root, query, limit=limit, scope=scope, as_of=as_of, **discovery_constraints)
                stages['attributed_capture'] = int((time.monotonic() - capture_started) * 1000)
                result['attributed_context'] = reports
                result['attributed_context_status'] = coverage
                from .attributed_source_recall import attributed_source_context
                source_started = time.monotonic()
                sources, source_coverage = attributed_source_context(
                    self.context.root, query, limit=limit, scope=scope, as_of=as_of, **discovery_constraints,
                    snapshot_fingerprint=refresh_memo.fingerprint,
                    page_texts=(refresh_memo.page_texts if refresh_memo.result
                                and refresh_memo.source_generation == generation else None))
                stages['attributed_source'] = int((time.monotonic() - source_started) * 1000)
                result['attributed_source_context'] = sources
                result['attributed_source_status'] = source_coverage
            else:
                mark_generation_changed(result)
                result['attributed_context'] = []
                result['attributed_source_context'] = []
                result['attributed_source_status'] = {'returned': 0, 'discovery_complete': False,
                    'warnings': ['source_generation_changed']}
                result['attributed_context_status'] = {'returned': 0, 'discovery_complete': False,
                    'warnings': ['source_generation_changed']}
        stages['attribution'] = int((time.monotonic() - attribution_started) * 1000)
        result['stage_timings_ms'] = stages
        return result, checked_verdict
