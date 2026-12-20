"""Semantic and hybrid search independent of Vault inheritance."""
from contextlib import closing
from dataclasses import dataclass
import sqlite3
from typing import Any
from .semantic_context import SemanticSearchContext, HybridSearchContext


@dataclass(frozen=True)
class SemanticSearchService:
    context: SemanticSearchContext

    def search(self, query: str, limit: int = 10, *, snapshot=None) -> list[dict[str, Any]]:
        self.context.ensure_recovered()
        query_text = str(query).strip()
        if not query_text:
            return []
        model = self.context.model()
        dimensions = self.context.dimensions()
        lineage = self.context.lineage()
        self.context.require_provider()
        path = self.context.database_path
        needs_reindex = not path.exists()
        if path.exists():
            with closing(sqlite3.connect(path)) as conn, conn:
                self.context.ensure_schema(conn)
                needs_reindex = not self.context.is_fresh(conn)
                if not needs_reindex:
                    # The validated index defines eligible chunks. Re-chunking
                    # source pages also counts retracted pages excluded by the
                    # index, incorrectly triggering a full rebuild every query.
                    needs_reindex = bool(conn.execute(
                        """
                        SELECT EXISTS (
                            SELECT 1 FROM chunks
                            LEFT JOIN chunk_embeddings
                              ON chunk_embeddings.chunk_id = chunks.chunk_id
                             AND chunk_embeddings.provider = ?
                             AND chunk_embeddings.space_id = ?
                             AND chunk_embeddings.model = ?
                             AND chunk_embeddings.dimensions = ?
                             AND chunk_embeddings.content_hash = chunks.embedding_hash
                            WHERE chunk_embeddings.chunk_id IS NULL
                        )
                        """,
                        (lineage.provider, lineage.space_id, model, dimensions),
                    ).fetchone()[0])
        if needs_reindex:
            self.context.reindex()
        client = self.context.client()
        query_embedding = self.context.embed(client, query_text, model, dimensions)
        if not path.exists():
            return []
        with closing(sqlite3.connect(path)) as conn, conn:
            self.context.ensure_schema(conn)
            allowed_paths = snapshot.indexed_paths(conn) if snapshot else None
            rows = conn.execute(
                """
                SELECT chunks.path, documents.title, chunks.heading, chunks.text, chunk_embeddings.embedding_blob
                FROM chunk_embeddings
                JOIN chunks ON chunks.chunk_id = chunk_embeddings.chunk_id
                JOIN documents ON documents.path = chunks.path
                WHERE chunk_embeddings.provider = ?
                  AND chunk_embeddings.space_id = ?
                  AND chunk_embeddings.model = ?
                  AND chunk_embeddings.dimensions = ?
                  AND chunk_embeddings.content_hash = chunks.embedding_hash
                ORDER BY chunks.path, chunks.ordinal
                """,
                (lineage.provider, lineage.space_id, model, dimensions),
            ).fetchall()

        query_norm = self.context.norm(query_embedding) if rows else None
        results_by_path: dict[str, dict[str, Any]] = {}
        for rel_path, title, heading, text, embedding_blob in rows:
            if allowed_paths is not None and rel_path not in allowed_paths:
                continue
            embedding = self.context.decode(embedding_blob, dimensions)
            score = self.context.cosine(
                query_embedding,
                embedding,
                left_norm=query_norm,
            )
            snippet = f"{heading}\n{text}".strip()
            existing = results_by_path.get(rel_path)
            if existing is None or score > existing["score"]:
                results_by_path[rel_path] = {
                    "path": rel_path,
                    "title": title,
                    "snippet": snippet,
                    "score": score,
                }
        safe_limit = max(1, min(int(limit), 50))
        rerank_limit = max(safe_limit, self.context.candidate_limit())
        candidates = snapshot.current(results_by_path.values()) if snapshot else results_by_path.values()
        ranked = self.context.rank(candidates, query_text, rerank_limit)
        ranked = snapshot.current(ranked) if snapshot else ranked
        results = self.context.rerank(query_text, ranked, safe_limit)
        return snapshot.current(results) if snapshot else results



@dataclass(frozen=True)
class HybridSearchService:
    context: HybridSearchContext

    def search(self, query: str, limit: int = 10, *, category=None, tags=None, tag_match="and", snapshot=None) -> dict[str, Any]:
        safe_limit = max(1, min(int(limit), 50))
        from .taxonomy_filters import TaxonomyFilter
        selected = TaxonomyFilter.parse(category, tags, tag_match)
        constraints = {"allowed_paths": snapshot} if snapshot else {}
        lexical = self.context.lexical(query, **selected.kwargs)[:safe_limit]
        entity_results = self.context.entity(query, limit=safe_limit, **constraints)
        ranked_entity_results = self.context.strong_entities(entity_results)
        type_results = self.context.type_intent(
            query,
            candidate_paths=[item["path"] for item in ranked_entity_results],
            limit=safe_limit, **constraints,
        )
        if not self.context.provider_enabled:
            fusion = self.context.fusion(
                [
                    ("lexical", lexical, 1.0),
                    ("entity", ranked_entity_results, 1.4),
                    ("type", type_results, 1.0),
                ]
            )
            combined = self.context.combine([*lexical, *ranked_entity_results, *type_results], fusion)
            if snapshot:
                combined = {i["path"]: i for i in snapshot.current(combined.values())}
            ranked = self.context.rank(combined, query, safe_limit)
            return {
                "mode": "lexical_only",
                "reason": "OpenAI disabled; start server with --enable-openai for semantic results.",
                "results": snapshot.current(ranked) if snapshot else ranked,
            }
        semantic = self.context.semantic(query, limit=limit, **selected.kwargs)
        fusion = self.context.fusion(
            [
                ("semantic", semantic, 1.0),
                ("lexical", lexical, 1.0),
                ("entity", ranked_entity_results, 1.4),
                ("type", type_results, 1.0),
            ]
        )
        combined = self.context.combine([*lexical, *ranked_entity_results, *type_results], fusion)
        for item in semantic:
            existing = combined.get(item["path"], {"path": item["path"], "title": item["title"], "snippet": item["snippet"]})
            existing["semantic_score"] = item["score"]
            existing.setdefault("lexical_score", 0.0)
            existing["score"] = fusion[item["path"]]["score"]
            existing["rank_signals"] = fusion[item["path"]]["rank_signals"]
            combined[item["path"]] = existing
        if snapshot:
            combined = {i["path"]: i for i in snapshot.current(combined.values())}
        ranked = self.context.rank(combined, query, max(safe_limit, self.context.candidate_limit()))
        ranked = snapshot.current(ranked) if snapshot else ranked
        results = self.context.rerank(query, ranked, safe_limit)
        return {
            "mode": "hybrid",
            "results": snapshot.current(results) if snapshot else results,
        }
