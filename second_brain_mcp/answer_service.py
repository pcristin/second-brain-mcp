"""Answer coordination using explicit recall, evidence and verification ports."""
from typing import Any
from .answer_service_context import AnswerContext
from .filter_snapshot import FilteredWikiSnapshot


class AnswerService:
    def __init__(self, context: AnswerContext):
        self.context = context

    def answer_context(
        self,
        query: str,
        page_types: list[str] | None = None,
        limit: int = 5,
        *, as_of=None, category=None, tags=None, tag_match="and", project=None,
    ) -> dict[str, Any]:
        from .taxonomy_filters import TaxonomyFilter
        selected = TaxonomyFilter.parse(category, tags, tag_match)
        query_text = str(query or "").strip()
        safe_limit = max(1, min(int(limit), 10))
        if as_of is not None:
            from .temporal_selection import normalize_temporal_timestamp
            normalize_temporal_timestamp(as_of, field="as_of")
        when = {'as_of': as_of} if as_of else {}
        pinned = None
        if selected.active or project is not None:
            pinned = FilteredWikiSnapshot.capture(self.context.verification, selected,
                                                  page_types=page_types or (), project=project)
        recall = self.context.recall_context(
            query=query_text,
            page_types=page_types,
            limit=safe_limit,
            include_recent=False,
            include_semantic=False,
            include_derived_signals=False,
            refresh_index=False, **when, **selected.kwargs,
        )
        from .read_verification import enabled
        from .answer_routing import provider, routed_answer
        route = provider()
        if route in ("luna", "shadow"):
            result = routed_answer(self.context, route, query_text, recall, safe_limit,
                                   page_types=page_types, pinned=pinned, **when, **selected.kwargs)
            return {**result, **when}
        if enabled(self.context.verification):
            from .read_verification_views import verified_answer
            result = verified_answer(self.context, query_text, recall, safe_limit,
                                     page_types=page_types, pinned=pinned, **when, **selected.kwargs)
            return {**result, **when}
        if pinned:
            with self.context.verification.read_snapshot() as generation:
                items = []
                citations = []
                for rank, item in enumerate(recall["recommended_context"], start=1):
                    text = pinned.matching_text(item["path"]) if generation == pinned.generation else None
                    if text is None:
                        continue
                    items.append(item)
                    if self.context.has_answer_support(item):
                        citations.append(self.context.answer_citation(item, rank, query_text, page_text=text))
                recall["recommended_context"] = items
        else:
            citations = [
                self.context.answer_citation(item, rank, query_text)
                for rank, item in enumerate(recall["recommended_context"], start=1)
                if self.context.has_answer_support(item)
            ]
        citations = [citation for citation in citations if citation["snippet"]][:safe_limit]
        citations = sorted(
            citations,
            key=lambda citation: (-self.context.relevance_score(query_text, citation), citation["rank"], citation["path"]),
        )
        top_candidate_paths = [item["path"] for item in recall["recommended_context"][:safe_limit]]
        if not top_candidate_paths and not when:
            top_candidate_paths = self.weak_candidate_paths(query_text, page_types, safe_limit, **selected.kwargs) if selected.active else self.context.weak_candidate_paths(query_text, page_types, safe_limit)
            if pinned:
                top_candidate_paths = [item['path'] for item in pinned.current(
                    {'path': path} for path in top_candidate_paths)]
        if not query_text or not citations:
            missing_signals = list(recall.get("missing_signals", []))
            if not query_text and "empty_query" not in missing_signals:
                missing_signals.append("empty_query")
            if query_text and not citations:
                missing_signals.append("no_strong_supporting_context")
            return {
                "mode": recall["mode"],
                "query": query_text,
                "status": "missing_context",
                **when,
                "missing_context": True,
                "answer": "I could not find strong supporting wiki context for that question.",
                "citations": [],
                "top_candidate_paths": top_candidate_paths,
                "missing_signals": missing_signals,
            }

        answer = self.context.synthesize(query_text, citations)
        return {
            "mode": recall["mode"],
            "query": query_text,
            "status": "answered",
            **when,
            "missing_context": False,
            "answer": answer,
            "citations": citations,
            "top_candidate_paths": top_candidate_paths,
            "missing_signals": recall.get("missing_signals", []),
        }


    def weak_candidate_paths(
        self,
        query: str,
        page_types: list[str] | None,
        limit: int,
        *, category=None, tags=None, tag_match="and",
    ) -> list[str]:
        from .taxonomy_filters import TaxonomyFilter
        selected = TaxonomyFilter.parse(category, tags, tag_match)
        recall = self.context.recall_context(
            query=query,
            page_types=page_types,
            limit=limit,
            include_recent=True,
            include_semantic=False,
            include_derived_signals=False,
            refresh_index=False, **selected.kwargs,
        )
        paths = [
            item["path"]
            for item in recall["recommended_context"] or recall.get("recent_context", [])
            if item["path"] not in {"wiki/index.md", "wiki/log.md"}
        ]
        return paths[:limit]
