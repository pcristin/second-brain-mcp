"""Durable queue storage, coalescing, lineage and status."""
from __future__ import annotations
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import sqlite3
from typing import Any
from . import embedding_queue
from .vault_support import RETRIEVAL_DB_REL
from .embedding_job_context import EmbeddingQueueContext


@dataclass(frozen=True)
class EmbeddingQueueService:
    context: EmbeddingQueueContext

    @staticmethod
    def supersede(
        conn: sqlite3.Connection,
        *,
        provider: str,
        space_id: str,
        model: str,
        dimensions: int,
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        result_json = json.dumps(
            {
                "status": "superseded",
                "provider": provider,
                "space_id": space_id,
                "model": model,
                "dimensions": int(dimensions),
                "reason": "active_embedding_model_changed",
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        cursor = conn.execute(
            """
            UPDATE embedding_jobs
            SET status = 'superseded', updated_at = ?, result_json = ?, error = ?
            WHERE status IN ('queued', 'retry_wait')
              AND (
                provider <> ? OR space_id <> ?
                OR model <> ? OR dimensions <> ?
              )
            """,
            (
                now,
                result_json,
                "active embedding model changed; queued job no longer matches current cache target",
                provider,
                space_id,
                model,
                int(dimensions),
            ),
        )
        return max(int(cursor.rowcount), 0)


    def status(self) -> dict[str, Any]:
        path = self.context.database_path
        status: dict[str, Any] = embedding_queue.empty_queue_status()
        if not path.exists():
            return status
        try:
            with closing(sqlite3.connect(path)) as conn, conn:
                self.context.ensure_schema(conn)
                count_rows = conn.execute(
                    "SELECT status, count(*) FROM embedding_jobs GROUP BY status"
                ).fetchall()
                recent = conn.execute(
                    """
                    SELECT id, status, reason, job_limit, provider, space_id,
                           pending_before, attempts, created_at, updated_at,
                           error, retry_count, next_attempt_at, failure_code
                    FROM embedding_jobs
                    ORDER BY id DESC
                    LIMIT 5
                    """
                ).fetchall()
                retry_due = conn.execute("SELECT min(next_attempt_at) FROM embedding_jobs WHERE status='retry_wait'").fetchone()[0]
            status = embedding_queue.queue_status_from_rows(count_rows, recent)
            status["next_attempt_at"] = retry_due or ""
        except sqlite3.Error as exc:
            status["error"] = str(exc)
        return status


    def pending_count(self, conn: sqlite3.Connection, model: str, dimensions: int) -> int:
        lineage = self.context.lineage()
        return int(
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


    def enqueue(self, *, limit: int, reason: str) -> dict[str, Any]:
        path = self.context.database_path
        path.parent.mkdir(parents=True, exist_ok=True)
        model = self.context.model()
        dimensions = self.context.dimensions()
        lineage = self.context.lineage()
        now = datetime.now(timezone.utc).isoformat()
        with closing(sqlite3.connect(path)) as conn, conn:
            self.context.ensure_schema(conn)
            pending = (self.context.pending_count or self.pending_count)(conn, model, dimensions)
            active = conn.execute(
                """
                SELECT id, job_limit, pending_before
                FROM embedding_jobs
                WHERE status IN ('queued', 'retry_wait')
                  AND provider = ? AND space_id = ?
                  AND model = ? AND dimensions = ?
                ORDER BY id
                LIMIT 1
                """,
                (
                    lineage.provider,
                    lineage.space_id,
                    model,
                    dimensions,
                ),
            ).fetchone()
            if active is not None:
                job_id, active_limit, active_pending = active
                conn.execute(
                    """
                    UPDATE embedding_jobs
                    SET job_limit = ?, pending_before = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        max(int(active_limit), int(limit)),
                        max(int(active_pending), pending),
                        now,
                        int(job_id),
                    ),
                )
                return embedding_queue.enqueued_result(
                    job_id=int(job_id),
                    pending=max(int(active_pending), pending),
                    model=model,
                    dimensions=dimensions,
                    lineage=lineage.as_dict(),
                    cache_path=RETRIEVAL_DB_REL,
                    coalesced=True,
                )
            cursor = conn.execute(
                """
                INSERT INTO embedding_jobs (
                    status, reason, job_limit, provider, space_id, model,
                    dimensions, pending_before, attempts, created_at,
                    updated_at, result_json, error
                ) VALUES ('queued', ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, '', '')
                """,
                (
                    reason,
                    limit,
                    lineage.provider,
                    lineage.space_id,
                    model,
                    dimensions,
                    pending,
                    now,
                    now,
                ),
            )
            return embedding_queue.enqueued_result(
                job_id=int(cursor.lastrowid),
                pending=pending,
                model=model,
                dimensions=dimensions,
                lineage=lineage.as_dict(),
                cache_path=RETRIEVAL_DB_REL,
                coalesced=False,
            )
