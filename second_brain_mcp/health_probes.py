"""Local retrieval and vector health probes with explicit SQLite ownership."""
from __future__ import annotations
from contextlib import closing
from dataclasses import dataclass
import sqlite3
from pathlib import Path
from typing import Any, Callable
from .embedding_lineage import EmbeddingLineage
from .vault_support import RETRIEVAL_DB_REL


@dataclass(frozen=True)
class IndexHealthContext:
    database_path: Path
    lineage: Callable[[], EmbeddingLineage]
    ensure_schema: Callable[[sqlite3.Connection], None]
    is_fresh: Callable[[sqlite3.Connection], bool]


@dataclass(frozen=True)
class IndexHealthService:
    context: IndexHealthContext

    def coverage(self) -> dict[str, int]:
        path = self.context.database_path
        if not path.exists():
            return {
                "chunk_count": 0,
                "cache_entries": 0,
                "incompatible_cache_entries": 0,
                "matching_embeddings": 0,
                "pending_embeddings": 0,
            }
        lineage = self.context.lineage()
        try:
            with closing(sqlite3.connect(path)) as conn, conn:
                self.context.ensure_schema(conn)
                conn.commit()
                conn.execute("BEGIN")
                chunk_count = int(conn.execute("SELECT count(*) FROM chunks").fetchone()[0])
                cache_entries = int(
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
                total_entries = int(
                    conn.execute(
                        "SELECT count(*) FROM chunk_embeddings"
                    ).fetchone()[0]
                )
                matching_embeddings = int(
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
            return {
                "chunk_count": 0,
                "cache_entries": 0,
                "incompatible_cache_entries": 0,
                "matching_embeddings": 0,
                "pending_embeddings": 0,
            }
        return {
            "chunk_count": chunk_count,
            "cache_entries": cache_entries,
            "incompatible_cache_entries": max(total_entries - cache_entries, 0),
            "matching_embeddings": matching_embeddings,
            "pending_embeddings": max(chunk_count - matching_embeddings, 0),
        }


    def retrieval(self) -> dict[str, Any]:
        path = self.context.database_path
        status: dict[str, Any] = {
            "cache_path": RETRIEVAL_DB_REL,
            "db_exists": path.exists(),
            "available": False,
            "fresh": False,
            "chunk_identity_version": "",
            "retrieval_policy_version": "",
        }
        if not path.exists():
            return status
        try:
            with closing(sqlite3.connect(path)) as conn, conn:
                self.context.ensure_schema(conn)
                conn.commit()
                conn.execute("BEGIN")
                # Acquire the index coordinator before SQLite takes its first
                # read lock; rollback-journal writers commit in that order.
                status["fresh"] = self.context.is_fresh(conn)
                metadata = dict(conn.execute("SELECT key, value FROM index_metadata").fetchall())
                status["available"] = True
                status["chunk_identity_version"] = metadata.get("chunk_identity_version", "")
                status["retrieval_policy_version"] = metadata.get(
                    "retrieval_policy_version",
                    "",
                )
                status["document_count"] = int(conn.execute("SELECT count(*) FROM documents").fetchone()[0])
                status["chunk_count"] = int(conn.execute("SELECT count(*) FROM chunks").fetchone()[0])
        except sqlite3.Error as exc:
            status["available"] = False
            status["error"] = str(exc)
        return status
