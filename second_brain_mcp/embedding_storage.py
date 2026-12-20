"""Embedding cache persistence and legacy migration independent of Vault."""
from __future__ import annotations
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Callable
from .embedding_lineage import EmbeddingLineage
from .retrieval import embedding_to_blob, embedding_from_blob


@dataclass(frozen=True)
class EmbeddingStorageContext:
    database_path: Path
    cache_path: Path
    lineage: Callable[[], EmbeddingLineage]
    ensure_retrieval_schema: Callable[[sqlite3.Connection], None]
    ensure_cache_schema: Callable[[sqlite3.Connection], None] | None = None
    encode: Callable[[list[float]], bytes] = embedding_to_blob
    decode: Callable[[bytes, int], list[float]] = embedding_from_blob


@dataclass(frozen=True)
class EmbeddingStorage:
    context: EmbeddingStorageContext

    def _chunk_embedding_count(self) -> int:
        path = self.context.database_path
        if not path.exists():
            return 0
        try:
            lineage = self.context.lineage()
            with closing(sqlite3.connect(path)) as conn, conn:
                self.context.ensure_retrieval_schema(conn)
                return int(
                    conn.execute(
                        """
                        SELECT count(*)
                        FROM chunk_embeddings
                        WHERE provider = ? AND space_id = ?
                          AND model = ? AND dimensions = ?
                        """,
                        (
                            lineage.provider,
                            lineage.space_id,
                            lineage.model,
                            lineage.dimensions,
                        ),
                    ).fetchone()[0]
                )
        except sqlite3.Error:
            return 0

    def _valid_chunk_embedding_count(self) -> int:
        path = self.context.database_path
        if not path.exists():
            return 0
        try:
            lineage = self.context.lineage()
            with closing(sqlite3.connect(path)) as conn, conn:
                self.context.ensure_retrieval_schema(conn)
                return int(
                    conn.execute(
                        """
                        SELECT count(*)
                        FROM chunk_embeddings
                        JOIN chunks ON chunks.chunk_id = chunk_embeddings.chunk_id
                        WHERE chunk_embeddings.provider = ?
                          AND chunk_embeddings.space_id = ?
                          AND chunk_embeddings.model = ?
                          AND chunk_embeddings.dimensions = ?
                          AND chunk_embeddings.content_hash = chunks.embedding_hash
                        """,
                        (
                            lineage.provider,
                            lineage.space_id,
                            lineage.model,
                            lineage.dimensions,
                        ),
                    ).fetchone()[0]
                )
        except sqlite3.Error:
            return 0

    def _load_embedding_cache(self) -> dict[str, Any]:
        path = self.context.cache_path
        if not path.exists():
            return {"version": 2, "entries": {}}
        with closing(sqlite3.connect(path)) as conn, conn:
            (self.context.ensure_cache_schema or self._ensure_embedding_schema)(conn)
            rows = conn.execute(
                "SELECT cache_key, path, title, snippet, content_hash, model, dimensions, embedding_blob FROM embeddings"
            ).fetchall()
        entries = {}
        for cache_key, rel_path, title, snippet, content_hash, model, dimensions, embedding_blob in rows:
            entries[cache_key] = {
                "path": rel_path,
                "title": title,
                "snippet": snippet,
                "content_hash": content_hash,
                "model": model,
                "dimensions": int(dimensions),
                "embedding": self.context.decode(embedding_blob, int(dimensions)),
            }
        return {"version": 2, "entries": entries}

    def _write_embedding_cache(self, cache: dict[str, Any]) -> None:
        path = self.context.cache_path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as conn, conn:
            (self.context.ensure_cache_schema or self._ensure_embedding_schema)(conn)
            conn.execute("DELETE FROM embeddings")
            conn.executemany(
                """
                INSERT INTO embeddings (
                    cache_key, path, title, snippet, content_hash, model, dimensions, embedding_blob, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        cache_key,
                        entry["path"],
                        entry["title"],
                        entry.get("snippet", ""),
                        entry["content_hash"],
                        entry["model"],
                        int(entry["dimensions"]),
                        self.context.encode(entry.get("embedding", [])),
                        datetime.now(timezone.utc).isoformat(),
                    )
                    for cache_key, entry in sorted(cache.get("entries", {}).items())
                ],
            )

    @staticmethod
    def _embedding_to_blob(embedding: list[float]) -> bytes:
        return embedding_to_blob(embedding)

    @staticmethod
    def _embedding_from_blob(blob: bytes, dimensions: int) -> list[float]:
        return embedding_from_blob(blob, dimensions)

    @staticmethod
    def _ensure_embedding_schema(conn: sqlite3.Connection) -> None:
        existing_columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(embeddings)").fetchall()
        }
        if existing_columns and ("embedding_blob" not in existing_columns or "embedding_json" in existing_columns):
            conn.execute("ALTER TABLE embeddings RENAME TO embeddings_legacy")
            EmbeddingStorage._create_embedding_schema(conn)
            legacy_columns = {
                row[1]
                for row in conn.execute("PRAGMA table_info(embeddings_legacy)").fetchall()
            }
            select_embedding = "embedding_blob" if "embedding_blob" in legacy_columns else "embedding_json"
            legacy_rows = conn.execute(
                f"""
                SELECT cache_key, path, title, snippet, content_hash, model, dimensions, {select_embedding}, updated_at
                FROM embeddings_legacy
                """
            ).fetchall()
            for cache_key, rel_path, title, snippet, content_hash, model, dimensions, raw_embedding, updated_at in legacy_rows:
                if select_embedding == "embedding_json":
                    embedding_blob = embedding_to_blob(json.loads(raw_embedding))
                else:
                    embedding_blob = raw_embedding
                conn.execute(
                    """
                    INSERT INTO embeddings (
                        cache_key, path, title, snippet, content_hash, model, dimensions, embedding_blob, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (cache_key, rel_path, title, snippet, content_hash, model, dimensions, embedding_blob, updated_at),
                )
            conn.execute("DROP TABLE embeddings_legacy")
        else:
            EmbeddingStorage._create_embedding_schema(conn)

    @staticmethod
    def _create_embedding_schema(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS embeddings (
                cache_key TEXT PRIMARY KEY,
                path TEXT NOT NULL,
                title TEXT NOT NULL,
                snippet TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                model TEXT NOT NULL,
                dimensions INTEGER NOT NULL,
                embedding_blob BLOB NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_embeddings_path ON embeddings(path)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_embeddings_model_dimensions ON embeddings(model, dimensions)")
