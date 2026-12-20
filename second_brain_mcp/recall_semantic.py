"""Semantic recall with explicit lineage and short-lived SQLite ownership."""
from __future__ import annotations
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from typing import Any, Callable

from .semantic_corpus import VersionedVectors, corpus_rows


@dataclass(frozen=True)
class SemanticRecallContext:
    database_path: Path
    ensure_fresh: Callable[[], bool]
    ensure_schema: Callable[[sqlite3.Connection], None]
    model: str
    dimensions: int
    provider: str
    space_id: str
    decode_embedding: Callable[[bytes, int], list[float]]
    embedding_norm: Callable[[list[float]], float]
    similarity: Callable[..., float]
    rank_results: Callable[..., list[dict[str, Any]]]
    score_batch: Callable[[list[tuple], list[float], int], Iterator[float]] | None = None


@dataclass(frozen=True)
class SemanticRecallService:
    context: SemanticRecallContext

    def search(
        self,
        query_embedding: list[float],
        limit: int,
        *,
        query: str,
        refresh_index: bool = True,
        snapshot=None,
        page_types=(),
        scope=None,
    ) -> list[dict[str, Any]]:
        path = self.context.database_path
        if not path.exists() or not query_embedding:
            return []
        if refresh_index and not self.context.ensure_fresh():
            return []
        model = self.context.model
        dimensions = self.context.dimensions
        query_norm = None
        results_by_path: dict[str, dict[str, Any]] = {}
        metadata_by_path: dict[str, dict[str, Any]] = {}
        best_ordinals: dict[str, int] = {}
        with closing(sqlite3.connect(path)) as conn, conn:
            self.context.ensure_schema(conn)
            allowed_paths = snapshot.indexed_paths(conn) if snapshot else None
            restrictions = []
            parameters = [self.context.provider, self.context.space_id, model, dimensions]
            if page_types:
                placeholders = ", ".join("?" for _ in page_types)
                restrictions.append(f"AND documents.page_type IN ({placeholders})")
                parameters.extend(page_types)
            if scope:
                restrictions.append("AND documents.path IN (SELECT path FROM taxonomy_documents WHERE scope = ?)")
                parameters.append(scope)
            sql = """
                SELECT chunks.path,
                       documents.title,
                       chunks.heading,
                       chunks.text,
                       {vector_field},
                       documents.page_type,
                       documents.status,
                       chunks.ordinal{extra_field}
                FROM chunk_embeddings
                JOIN chunks ON chunks.chunk_id = chunk_embeddings.chunk_id
                JOIN documents ON documents.path = chunks.path
                WHERE chunk_embeddings.provider = ?
                  AND chunk_embeddings.space_id = ?
                  AND chunk_embeddings.model = ?
                  AND chunk_embeddings.dimensions = ?
                  AND chunk_embeddings.content_hash = chunks.embedding_hash
                  {restrictions}
                """
            def load_rows(*, projection=False, keyed=False):
                statement = sql.format(
                    vector_field="chunks.chunk_id" if projection else "chunk_embeddings.embedding_blob",
                    extra_field=", chunks.chunk_id" if keyed else "",
                    restrictions=" ".join(restrictions),
                )
                return conn.execute(statement, parameters).fetchall()

            if refresh_index and not restrictions and snapshot is None and self.context.score_batch:
                from .semantic_vectors import cosine_scores
                packed_dimensions = dimensions if self.context.score_batch is cosine_scores and dimensions >= 128 else None
                rows = corpus_rows(conn, path, tuple(parameters), load_rows, packed_dimensions=packed_dimensions,
                                   keyed=bool(packed_dimensions))
            else:
                rows = load_rows()
        # Fetch before scoring to release SQLite read locks before vector
        # work. No sort: only each winning chunk's ordinal matters for ties.
        if isinstance(rows, VersionedVectors):
            rows = rows.prepared()
        if allowed_paths is not None:
            rows = [row for row in rows if row[0] in allowed_paths]
        scores = None
        if (self.context.score_batch is not None and len(rows) >= 32
                and dimensions >= 128 and len(query_embedding) == dimensions):
            scores = self.context.score_batch(rows, query_embedding, dimensions)
        for rel_path, title, heading, text, embedding_blob, page_type, status, ordinal in rows:
            metadata_by_path[rel_path] = {
                "path": rel_path, "page_type": page_type, "status": status,
            }
            if scores is None:
                if query_norm is None:
                    query_norm = self.context.embedding_norm(query_embedding)
                embedding = self.context.decode_embedding(embedding_blob, dimensions)
                score = self.context.similarity(query_embedding, embedding, left_norm=query_norm)
            else:
                score = next(scores)
            existing = results_by_path.get(rel_path)
            if (existing is None or score > existing["score"]
                    or (score == existing["score"] and ordinal < best_ordinals[rel_path])):
                results_by_path[rel_path] = {
                    "path": rel_path, "title": title,
                    "snippet": f"{heading}\n{text}".strip(), "score": score,
                }
                best_ordinals[rel_path] = ordinal
        safe_limit = max(1, min(int(limit), 50))
        return self.context.rank_results(
            results_by_path.values(),
            query,
            safe_limit,
            metadata_by_path=metadata_by_path if refresh_index else None,
        )
