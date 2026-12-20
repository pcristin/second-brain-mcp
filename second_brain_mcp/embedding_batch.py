"""Provider batch execution with SQLite closed before external work."""
from __future__ import annotations
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import sqlite3
from typing import Any
from . import embedding_queue
from .vault_support import RETRIEVAL_DB_REL
from .metrics import record_metric
from .embedding_job_context import EmbeddingBatchContext
from .retrieval import embedding_input_text


@dataclass(frozen=True)
class EmbeddingBatchService:
    context: EmbeddingBatchContext

    def reindex_pending(self, limit: int = 25) -> dict[str, Any]:
        model = self.context.model()
        dimensions = self.context.dimensions()
        lineage = self.context.lineage()
        self.context.require_provider()
        client = self.context.client()
        try:
            safe_limit = int(limit)
        except (TypeError, ValueError) as exc:
            raise ValueError("limit must be an integer") from exc
        if safe_limit < 1:
            raise ValueError("limit must be positive")

        path = self.context.database_path
        index_refresh = self.context.refresh_status()
        if index_refresh is None:
            self.context.rebuild()
            index_refresh = "rebuilt"
        with closing(sqlite3.connect(path)) as conn, conn:
            self.context.ensure_schema(conn)
            superseded_jobs = self.context.supersede(
                conn,
                provider=lineage.provider,
                space_id=lineage.space_id,
                model=model,
                dimensions=dimensions,
            )
            indexed = int(conn.execute("SELECT count(*) FROM chunks").fetchone()[0])
            pending_before = int(
                conn.execute(
                    """
                    SELECT count(*)
                    FROM chunks
                    LEFT JOIN chunk_embeddings ON chunk_embeddings.chunk_id = chunks.chunk_id
                      AND chunk_embeddings.provider = ?
                      AND chunk_embeddings.space_id = ?
                      AND chunk_embeddings.model = ?
                      AND chunk_embeddings.dimensions = ?
                      AND chunk_embeddings.content_hash = chunks.embedding_hash
                    WHERE chunk_embeddings.chunk_id IS NULL
                    """,
                    (
                        lineage.provider,
                        lineage.space_id,
                        model,
                        dimensions,
                    ),
                ).fetchone()[0]
            )
            chunk_rows = conn.execute(
                """
                SELECT chunks.chunk_id, chunks.path, documents.title, chunks.heading, chunks.text, chunks.embedding_hash,
                       COALESCE(taxonomy_documents.metadata_json, '{}')
                FROM chunks
                JOIN documents ON documents.path = chunks.path
                LEFT JOIN taxonomy_documents ON taxonomy_documents.path = chunks.path
                LEFT JOIN chunk_embeddings ON chunk_embeddings.chunk_id = chunks.chunk_id
                  AND chunk_embeddings.provider = ?
                  AND chunk_embeddings.space_id = ?
                  AND chunk_embeddings.model = ?
                  AND chunk_embeddings.dimensions = ?
                  AND chunk_embeddings.content_hash = chunks.embedding_hash
                WHERE chunk_embeddings.chunk_id IS NULL
                ORDER BY chunks.path, chunks.ordinal
                LIMIT ?
                """,
                (
                    lineage.provider,
                    lineage.space_id,
                    model,
                    dimensions,
                    safe_limit,
                ),
            ).fetchall()

        embeddings_to_write = []
        failures = []
        for chunk_id, rel_path, title, heading, text, embedding_hash, taxonomy_json in chunk_rows:
            embedding_text = embedding_input_text(title, heading, text, json.loads(taxonomy_json))
            try:
                embedding = self.context.embed(client, embedding_text, model, dimensions)
            except Exception as exc:
                failures.append(self.context.failure_record(chunk_id, rel_path, heading, exc))
                # A provider outage affects the whole batch. Persist successes,
                # leave unattempted chunks missing, and let the durable timer wait.
                if failures[-1].get("retryable"):
                    break
                continue
            embeddings_to_write.append(
                (
                    chunk_id,
                    embedding_hash,
                    lineage.provider,
                    lineage.space_id,
                    model,
                    dimensions,
                    self.context.encode(embedding),
                    datetime.now(timezone.utc).isoformat(),
                )
            )

        with closing(sqlite3.connect(path)) as conn, conn:
            self.context.ensure_schema(conn)
            conn.executemany(
                """
                INSERT OR REPLACE INTO chunk_embeddings (
                    chunk_id, content_hash, provider, space_id, model,
                    dimensions, embedding_blob, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                embeddings_to_write,
            )
            remaining = int(
                conn.execute(
                    """
                    SELECT count(*)
                    FROM chunks
                    LEFT JOIN chunk_embeddings ON chunk_embeddings.chunk_id = chunks.chunk_id
                      AND chunk_embeddings.provider = ?
                      AND chunk_embeddings.space_id = ?
                      AND chunk_embeddings.model = ?
                      AND chunk_embeddings.dimensions = ?
                      AND chunk_embeddings.content_hash = chunks.embedding_hash
                    WHERE chunk_embeddings.chunk_id IS NULL
                    """,
                    (
                        lineage.provider,
                        lineage.space_id,
                        model,
                        dimensions,
                    ),
                ).fetchone()[0]
            )

        result = {
            "indexed": indexed,
            "pending_before": pending_before,
            "updated": len(embeddings_to_write),
            "failed": len(failures),
            "retryable_failures": sum(bool(f.get("retryable")) for f in failures),
            "failure_code": next((f["failure_code"] for f in failures if not f.get("retryable")), failures[0]["failure_code"] if failures else ""),
            "retry_after_seconds": max((f.get("retry_after_seconds", 0) for f in failures), default=0),
            "failures": failures[:10],
            "remaining": remaining,
            "model": model,
            "dimensions": dimensions,
            "lineage": lineage.as_dict(),
            "superseded_jobs": superseded_jobs,
            "index_refresh": index_refresh,
            "cache_path": RETRIEVAL_DB_REL,
        }
        record_metric(
            self.context.root,
            "embedding_reindex",
            kind="pending",
            ok=not failures,
            updated=result["updated"],
            remaining=result["remaining"],
            failed=result["failed"],
            indexed=result["indexed"],
            provider=lineage.provider,
            space_id=lineage.space_id,
            model=model,
            dimensions=dimensions,
        )
        return result


    def reindex_all(self) -> dict[str, Any]:
        model = self.context.model()
        dimensions = self.context.dimensions()
        lineage = self.context.lineage()
        self.context.require_provider()
        client = self.context.client()
        self.context.rebuild()
        path = self.context.database_path
        indexed = reused = updated = 0
        removed = 0

        with closing(sqlite3.connect(path)) as conn, conn:
            self.context.ensure_schema(conn)
            chunk_rows = conn.execute(
                """
                SELECT chunks.chunk_id, chunks.path, documents.title, chunks.heading, chunks.text, chunks.embedding_hash,
                       COALESCE(taxonomy_documents.metadata_json, '{}')
                FROM chunks
                JOIN documents ON documents.path = chunks.path
                LEFT JOIN taxonomy_documents ON taxonomy_documents.path = chunks.path
                ORDER BY chunks.path, chunks.ordinal
                """
            ).fetchall()
            current_hashes = {row[0]: row[5] for row in chunk_rows}
            old_rows = conn.execute(
                """
                SELECT chunk_id, content_hash
                FROM chunk_embeddings
                WHERE provider = ? AND space_id = ?
                  AND model = ? AND dimensions = ?
                """,
                (
                    lineage.provider,
                    lineage.space_id,
                    model,
                    dimensions,
                ),
            ).fetchall()
            old_entries = {chunk_id: content_hash for chunk_id, content_hash in old_rows}
            stale_ids = [
                chunk_id
                for chunk_id, content_hash in old_entries.items()
                if current_hashes.get(chunk_id) != content_hash
            ]
            removed = len(stale_ids)

        embeddings_to_write = []
        failures = []
        for chunk_id, rel_path, title, heading, text, embedding_hash, taxonomy_json in chunk_rows:
            indexed += 1
            if old_entries.get(chunk_id) == embedding_hash:
                reused += 1
                continue
            embedding_text = embedding_input_text(title, heading, text, json.loads(taxonomy_json))
            try:
                embedding = self.context.embed(client, embedding_text, model, dimensions)
            except Exception as exc:
                failures.append(self.context.failure_record(chunk_id, rel_path, heading, exc))
                continue
            embeddings_to_write.append(
                (
                    chunk_id,
                    embedding_hash,
                    lineage.provider,
                    lineage.space_id,
                    model,
                    dimensions,
                    self.context.encode(embedding),
                    datetime.now(timezone.utc).isoformat(),
                )
            )
            updated += 1

        with closing(sqlite3.connect(path)) as conn, conn:
            self.context.ensure_schema(conn)
            if stale_ids:
                conn.executemany(
                    """
                    DELETE FROM chunk_embeddings
                    WHERE chunk_id = ? AND provider = ? AND space_id = ?
                      AND model = ? AND dimensions = ?
                    """,
                    [
                        (
                            chunk_id,
                            lineage.provider,
                            lineage.space_id,
                            model,
                            dimensions,
                        )
                        for chunk_id in stale_ids
                    ],
                )
            conn.executemany(
                """
                INSERT OR REPLACE INTO chunk_embeddings (
                    chunk_id, content_hash, provider, space_id, model,
                    dimensions, embedding_blob, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                embeddings_to_write,
            )
            remaining = int(
                conn.execute(
                    """
                    SELECT count(*)
                    FROM chunks
                    LEFT JOIN chunk_embeddings ON chunk_embeddings.chunk_id = chunks.chunk_id
                      AND chunk_embeddings.provider = ?
                      AND chunk_embeddings.space_id = ?
                      AND chunk_embeddings.model = ?
                      AND chunk_embeddings.dimensions = ?
                      AND chunk_embeddings.content_hash = chunks.embedding_hash
                    WHERE chunk_embeddings.chunk_id IS NULL
                    """,
                    (
                        lineage.provider,
                        lineage.space_id,
                        model,
                        dimensions,
                    ),
                ).fetchone()[0]
            )

        result = {
            "indexed": indexed,
            "reused": reused,
            "updated": updated,
            "removed": removed,
            "failed": len(failures),
            "failures": failures[:10],
            "remaining": remaining,
            "model": model,
            "dimensions": dimensions,
            "lineage": lineage.as_dict(),
            "cache_path": RETRIEVAL_DB_REL,
        }
        record_metric(
            self.context.root,
            "embedding_reindex",
            kind="full",
            ok=not failures,
            updated=updated,
            remaining=remaining,
            failed=result["failed"],
            indexed=indexed,
            provider=lineage.provider,
            space_id=lineage.space_id,
            model=model,
            dimensions=dimensions,
        )
        return result
