"""Privacy-safe SQLite cache for recall query embeddings."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .embedding_lineage import LEGACY_PROVIDER, LEGACY_SPACE_ID
from .retrieval import embedding_from_blob, embedding_to_blob


class QueryEmbeddingCache:
    def __init__(
        self,
        path: Path,
        *,
        capacity: int = 512,
        ttl_days: float = 30,
        taxonomy_identity: dict | None = None,
    ) -> None:
        self.path = Path(path)
        self.taxonomy_identity = taxonomy_identity
        self.capacity = max(1, int(capacity))
        self.ttl_days = max(0.0, float(ttl_days))
        self._hits = 0
        self._misses = 0
        self._expired = 0
        self._evictions = 0
        self._invalidations = 0

    @staticmethod
    def ensure_schema(conn: sqlite3.Connection) -> None:
        columns = {
            row[1]
            for row in conn.execute(
                "PRAGMA table_info(query_embeddings)"
            ).fetchall()
        }
        if columns and not {"provider", "space_id"}.issubset(columns):
            conn.execute(
                "ALTER TABLE query_embeddings RENAME TO query_embeddings_legacy"
            )
            QueryEmbeddingCache._create_schema(conn)
            conn.execute(
                """
                INSERT INTO query_embeddings (
                    query_hash, provider, space_id, model, dimensions,
                    embedding_blob, created_at, last_used_at
                )
                SELECT query_hash, ?, ?, model, dimensions, embedding_blob,
                       created_at, last_used_at
                FROM query_embeddings_legacy
                """,
                (LEGACY_PROVIDER, LEGACY_SPACE_ID),
            )
            conn.execute("DROP TABLE query_embeddings_legacy")
        else:
            QueryEmbeddingCache._create_schema(conn)
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_query_embeddings_last_used
            ON query_embeddings(last_used_at)
            """
        )

    @staticmethod
    def _create_schema(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS query_embeddings (
                query_hash TEXT NOT NULL,
                provider TEXT NOT NULL,
                space_id TEXT NOT NULL,
                model TEXT NOT NULL,
                dimensions INTEGER NOT NULL,
                embedding_blob BLOB NOT NULL,
                created_at TEXT NOT NULL,
                last_used_at TEXT NOT NULL,
                PRIMARY KEY (
                    query_hash, provider, space_id, model, dimensions
                )
            )
            """
        )

    def get(
        self,
        query: str,
        model: str,
        dimensions: int,
        *,
        provider: str = LEGACY_PROVIDER,
        space_id: str = LEGACY_SPACE_ID,
    ) -> list[float] | None:
        normalized_model = str(model).strip()
        safe_dimensions = int(dimensions)
        normalized_provider = str(provider).strip()
        normalized_space_id = str(space_id).strip()
        query_hash = self._query_hash(
            query,
            normalized_provider,
            normalized_space_id,
            normalized_model,
            safe_dimensions,
            self.taxonomy_identity,
        )
        if not self.path.exists():
            self._misses += 1
            return None

        now = datetime.now(timezone.utc)
        with sqlite3.connect(self.path) as conn:
            self.ensure_schema(conn)
            row = conn.execute(
                """
                SELECT embedding_blob, created_at
                FROM query_embeddings
                WHERE query_hash = ? AND provider = ? AND space_id = ?
                  AND model = ? AND dimensions = ?
                """,
                (
                    query_hash,
                    normalized_provider,
                    normalized_space_id,
                    normalized_model,
                    safe_dimensions,
                ),
            ).fetchone()
            if row is None:
                self._misses += 1
                return None

            try:
                created_at = datetime.fromisoformat(str(row[1]))
                if created_at.tzinfo is None:
                    created_at = created_at.replace(tzinfo=timezone.utc)
            except ValueError:
                self._delete_entry(
                    conn,
                    query_hash,
                    normalized_provider,
                    normalized_space_id,
                    normalized_model,
                    safe_dimensions,
                )
                self._invalidations += 1
                self._misses += 1
                return None

            if now - created_at > timedelta(days=self.ttl_days):
                self._delete_entry(
                    conn,
                    query_hash,
                    normalized_provider,
                    normalized_space_id,
                    normalized_model,
                    safe_dimensions,
                )
                self._expired += 1
                self._misses += 1
                return None

            try:
                embedding = embedding_from_blob(row[0], safe_dimensions)
            except ValueError:
                self._delete_entry(
                    conn,
                    query_hash,
                    normalized_provider,
                    normalized_space_id,
                    normalized_model,
                    safe_dimensions,
                )
                self._invalidations += 1
                self._misses += 1
                return None
            conn.execute(
                """
                UPDATE query_embeddings
                SET last_used_at = ?
                WHERE query_hash = ? AND provider = ? AND space_id = ?
                  AND model = ? AND dimensions = ?
                """,
                (
                    now.isoformat(),
                    query_hash,
                    normalized_provider,
                    normalized_space_id,
                    normalized_model,
                    safe_dimensions,
                ),
            )

        self._hits += 1
        return embedding

    def put(
        self,
        query: str,
        model: str,
        dimensions: int,
        embedding: list[float],
        *,
        provider: str = LEGACY_PROVIDER,
        space_id: str = LEGACY_SPACE_ID,
    ) -> None:
        normalized_model = str(model).strip()
        safe_dimensions = int(dimensions)
        normalized_provider = str(provider).strip()
        normalized_space_id = str(space_id).strip()
        if not normalized_model:
            raise ValueError("model is required")
        if not normalized_provider or not normalized_space_id:
            raise ValueError("provider and space_id are required")
        if safe_dimensions < 1:
            raise ValueError("dimensions must be positive")
        if len(embedding) != safe_dimensions:
            raise ValueError(
                f"embedding has {len(embedding)} dimensions, expected {safe_dimensions}"
            )

        query_hash = self._query_hash(
            query,
            normalized_provider,
            normalized_space_id,
            normalized_model,
            safe_dimensions,
            self.taxonomy_identity,
        )
        now = datetime.now(timezone.utc).isoformat()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as conn:
            self.ensure_schema(conn)
            conn.execute(
                """
                INSERT INTO query_embeddings(
                    query_hash,
                    provider,
                    space_id,
                    model,
                    dimensions,
                    embedding_blob,
                    created_at,
                    last_used_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(
                    query_hash, provider, space_id, model, dimensions
                ) DO UPDATE SET
                    embedding_blob = excluded.embedding_blob,
                    created_at = excluded.created_at,
                    last_used_at = excluded.last_used_at
                """,
                (
                    query_hash,
                    normalized_provider,
                    normalized_space_id,
                    normalized_model,
                    safe_dimensions,
                    embedding_to_blob(embedding),
                    now,
                    now,
                ),
            )
            entry_count = int(
                conn.execute("SELECT count(*) FROM query_embeddings").fetchone()[0]
            )
            excess = max(0, entry_count - self.capacity)
            if excess:
                conn.execute(
                    """
                    DELETE FROM query_embeddings
                    WHERE rowid IN (
                        SELECT rowid
                        FROM query_embeddings
                        ORDER BY last_used_at ASC, created_at ASC, query_hash ASC
                        LIMIT ?
                    )
                    """,
                    (excess,),
                )
                self._evictions += excess

    def stats(self) -> dict[str, int | float]:
        entries = 0
        if self.path.exists():
            with sqlite3.connect(self.path) as conn:
                self.ensure_schema(conn)
                entries = int(
                    conn.execute("SELECT count(*) FROM query_embeddings").fetchone()[0]
                )
        return {
            "entries": entries,
            "capacity": self.capacity,
            "ttl_days": self.ttl_days,
            "hits": self._hits,
            "misses": self._misses,
            "expired": self._expired,
            "evictions": self._evictions,
            "invalidations": self._invalidations,
        }

    @staticmethod
    def _query_hash(
        query: str,
        provider: str,
        space_id: str,
        model: str,
        dimensions: int,
        taxonomy_identity: dict | None = None,
    ) -> str:
        normalized_query = " ".join(str(query).split()).casefold()
        material = (
            f"v2\0{provider}\0{space_id}\0{model}\0{dimensions}\0"
            f"{normalized_query}"
        ).encode("utf-8")
        if taxonomy_identity:
            identity = json.dumps(taxonomy_identity, sort_keys=True).encode("utf-8")
            material = b"taxonomy-filter-v1\0" + identity + b"\0" + material
        return hashlib.sha256(material).hexdigest()

    @staticmethod
    def _delete_entry(
        conn: sqlite3.Connection,
        query_hash: str,
        provider: str,
        space_id: str,
        model: str,
        dimensions: int,
    ) -> None:
        conn.execute(
            """
            DELETE FROM query_embeddings
            WHERE query_hash = ? AND provider = ? AND space_id = ?
              AND model = ? AND dimensions = ?
            """,
            (query_hash, provider, space_id, model, dimensions),
        )
