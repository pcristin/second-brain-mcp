"""Semantic/hybrid result ranking with explicit metadata and status policy."""
from dataclasses import dataclass
from typing import Any, Iterable
from .retrieval import apply_term_coverage_rank
from .semantic_context import SemanticRankingContext
from .recall_evidence import artifact_factor


@dataclass(frozen=True)
class SemanticRankingService:
    context: SemanticRankingContext

    def rank_semantic(
        self,
        results: Iterable[dict[str, Any]],
        query: str,
        limit: int,
        *,
        metadata_by_path: dict[str, dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        ranked = []
        query_terms = self.context.search_terms(query)
        query_term_set = set(query_terms)
        explicit_artifact_query = bool(query_term_set & {"changelog", "index", "latest", "log", "logs", "recent"})
        for item in results:
            # Recall supplies metadata from its validated SQLite snapshot.
            # Other callers retain fresh source lookup behavior.
            metadata = (metadata_by_path or {}).get(str(item.get("path", "")))
            if metadata is None:
                metadata = (self.context.metadata or self.metadata)(item)
            score = float(item.get("score", 0.0))
            signals = list(item.get("rank_signals", ["semantic"]))
            score, signals = apply_term_coverage_rank(
                score,
                signals,
                query_terms,
                f"{item.get('title', '')}\n{item.get('snippet', '')}",
            )
            if not explicit_artifact_query and (self.context.is_artifact or self.is_artifact)(metadata):
                score *= artifact_factor(metadata, item.get("title", ""), query_term_set)
                if "demoted_artifact" not in signals:
                    signals.append("demoted_artifact")
            score, signals = self.context.status_rank(score, signals, metadata, query)
            ranked.append({**item, "score": score, "rank_signals": signals})
        return sorted(ranked, key=lambda item: (-item["score"], item["path"]))[:limit]


    def rank_hybrid(
        self,
        combined: dict[str, dict[str, Any]],
        query: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        ranked = []
        query_terms = set(self.context.search_terms(query))
        explicit_artifact_query = bool(query_terms & {"changelog", "index", "latest", "log", "logs", "recent"})
        for item in combined.values():
            metadata = (self.context.metadata or self.metadata)(item)
            score = float(item.get("score", 0.0))
            signals = list(item.get("rank_signals", []))
            if not explicit_artifact_query and (self.context.is_artifact or self.is_artifact)(metadata):
                score *= artifact_factor(metadata, item.get("title", ""), query_terms)
                if "demoted_artifact" not in signals:
                    signals.append("demoted_artifact")
            score, signals = self.context.status_rank(score, signals, metadata, query)
            ranked.append({**item, "score": score, "rank_signals": signals})
        return sorted(ranked, key=lambda item: (-item["score"], item["path"]))[:limit]


    def metadata(self, item: dict[str, Any]) -> dict[str, Any]:
        rel_path = str(item.get("path", ""))
        try:
            return self.context.page_metadata(rel_path)
        except (OSError, ValueError):
            return {
                "path": rel_path,
                "title": str(item.get("title", "")),
                "page_type": str(item.get("page_type") or self.context.infer_page_type(rel_path)),
            }


    @staticmethod
    def is_artifact(metadata: dict[str, Any]) -> bool:
        path = str(metadata.get("path", "")).lower()
        page_type = str(metadata.get("page_type", "")).lower()
        return page_type == "log" or path == "wiki/log.md" or path.endswith("/index.md")
