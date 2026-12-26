"""Local signal gathering without provider calls or Vault inheritance."""
from dataclasses import dataclass
from typing import Any
from .recall_context import LocalRecallContext
from .recall_request import RecallRequest
from .taxonomy_filters import TaxonomyFilter
from .recall_diagnostics import measure_local_recall_step


@dataclass(frozen=True)
class LocalRecallService:
    context: LocalRecallContext

    def gather(
        self,
        request: RecallRequest,
    ) -> dict[str, Any]:
        selected = TaxonomyFilter.parse(request.category, request.tags, request.tag_match)
        query_text = request.query
        safe_limit = request.limit
        allowed_types = {
            self.context.validate_page_type(page_type)
            for page_type in request.page_types
        }
        missing_signals: list[str] = []
        with measure_local_recall_step("freshness"):
            if not query_text:
                missing_signals.append("empty_query")
            elif request.refresh_index and not self.context.ensure_fresh():
                self.context.rebuild_index()

        allowed = request.project_paths
        if (allowed_types or selected.active or request.scope or allowed is not None) and self.context.eligible_paths:
            eligible = self.context.eligible_paths(selected, page_types=allowed_types, scope=request.scope)
            allowed = eligible if allowed is None else eligible.intersection(allowed)
        constraints = {"allowed_paths": allowed} if allowed is not None else {}
        with measure_local_recall_step("lexical"):
            lexical = []
            if query_text:
                if allowed is not None:
                    # A scope-only or unrestricted backend cannot enforce a path set.
                    if self.context.search_eligible is None:
                        missing_signals.append("filtered_lexical_unavailable")
                        matches = []
                    else:
                        matches = self.context.search_eligible(query_text, allowed)
                elif request.scope and self.context.scoped_search:
                    matches = self.context.scoped_search(query_text, request.scope, **selected.kwargs)
                else:
                    matches = self.context.search_wiki(query_text, **selected.kwargs)
                lexical = matches[:max(safe_limit * 3, 12)]
            if query_text and not lexical:
                missing_signals.append("no_lexical_matches")

        taxonomy = (self.context.taxonomy_search(request)
                    if query_text and self.context.taxonomy_search is not None else [])

        with measure_local_recall_step("entity"):
            entity_results = (
                self.context.entity_search(
                    query_text, limit=max(safe_limit * 3, 12), **constraints,
                    lexical_paths=[item["path"] for item in lexical],
                )
                if query_text and request.include_derived_signals
                else []
            )
            ranked_entity_results = self.context.strong_entity_results(entity_results)

        with measure_local_recall_step("type"):
            type_results = (
                self.context.type_intent_results(
                    query_text,
                    candidate_paths=[
                        item["path"] for item in ranked_entity_results
                    ],
                    limit=max(safe_limit * 3, 12), **constraints,
                )
                if query_text and request.include_derived_signals
                else []
            )

        with measure_local_recall_step("graph"):
            graph_results = (
                self.context.graph_results(
                    query_text,
                    limit=max(safe_limit * 3, 12), **constraints,
                )
                if query_text and request.include_derived_signals
                else []
            )

        with measure_local_recall_step("recent"):
            recent_items = (
                self.context.list_recent(limit=max(safe_limit * 2, 10), **constraints)
                if request.include_recent
                else []
            )

        with measure_local_recall_step("embedding_count"):
            chunk_embedding_count = self.context.embedding_count()
            if request.include_semantic and query_text and not chunk_embedding_count:
                missing_signals.append("semantic_cache_empty")
            elif not request.include_semantic and self.context.openai_enabled and query_text:
                missing_signals.append("semantic_disabled")
        return {
            "allowed_types": allowed_types,
            "lexical": lexical,
            "taxonomy": taxonomy,
            "entity": ranked_entity_results,
            "type": type_results,
            "graph": graph_results,
            "recent": recent_items,
            "missing_signals": missing_signals,
        }
