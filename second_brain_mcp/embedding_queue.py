"""Embedding queue status and result helpers."""

from __future__ import annotations

from typing import Any, Iterable


def empty_queue_status() -> dict[str, int]:
    return {"queued": 0, "running": 0, "done": 0, "failed": 0, "retry_wait": 0}


def queue_status_from_rows(
    count_rows: Iterable[tuple[Any, Any]],
    recent_rows: Iterable[
        tuple[Any, Any, Any, Any, Any, Any, Any, Any, Any, Any, Any]
    ],
) -> dict[str, Any]:
    status: dict[str, Any] = empty_queue_status()
    for row_status, count in count_rows:
        status[str(row_status)] = int(count)
    status["recent"] = [_recent_item(tuple(row)) for row in recent_rows]
    return status


def _recent_item(row: tuple[Any, ...]) -> dict[str, Any]:
    if len(row) == 9:
        row = (*row[:4], "legacy", "legacy-unknown", *row[4:])
    retry_count, next_attempt_at, failure_code = row[11:] if len(row) > 11 else (0, "", "")
    row = row[:11]
    (
        job_id,
        job_status,
        reason,
        job_limit,
        provider,
        space_id,
        pending_before,
        attempts,
        created_at,
        updated_at,
        error,
    ) = row
    return {
        "id": int(job_id),
        "status": job_status,
        "reason": reason,
        "limit": int(job_limit),
        "provider": provider,
        "space_id": space_id,
        "pending_before": int(pending_before),
        "attempts": int(attempts),
        "created_at": created_at,
        "updated_at": updated_at,
        "error": error,
        "retry_count": retry_count,
        "next_attempt_at": next_attempt_at,
        "failure_code": failure_code,
    }


def no_pending_result() -> dict[str, Any]:
    return {
        "queued": False,
        "pending_before": 0,
        "updated": 0,
        "remaining": 0,
        "reason": "no_pending_embeddings",
    }


def batch_outcome(
    result: dict[str, Any],
    exc: Exception | None = None,
) -> tuple[str, str]:
    if exc is not None:
        return "failed", f"embedding queue job failed: {type(exc).__name__}"
    if result.get("failed", 0):
        return (
            "failed",
            f"embedding refresh failed for {result['failed']} chunk(s)",
        )
    if result.get("remaining", 0):
        return "queued", ""
    return "done", ""


def queued_continuation_id(
    conn: Any,
    *,
    job_id: int,
    provider: str,
    space_id: str,
    model: str,
    dimensions: int,
) -> int | None:
    row = conn.execute(
        """
        SELECT id FROM embedding_jobs
        WHERE id <> ? AND status = 'queued'
          AND provider = ? AND space_id = ?
          AND model = ? AND dimensions = ?
        ORDER BY id LIMIT 1
        """,
        (job_id, provider, space_id, model, dimensions),
    ).fetchone()
    return int(row[0]) if row is not None else None


def enqueued_result(
    *,
    job_id: int,
    pending: int,
    model: str,
    dimensions: int,
    cache_path: str,
    lineage: dict[str, Any] | None = None,
    coalesced: bool = False,
    index_refresh: str = "deferred",
) -> dict[str, Any]:
    result = {
        "queued": True,
        "job_id": int(job_id),
        "pending_before": int(pending),
        "updated": 0,
        "remaining": int(pending),
        "model": model,
        "dimensions": int(dimensions),
        "cache_path": cache_path,
        "coalesced": bool(coalesced),
        "index_refresh": index_refresh,
    }
    if lineage is not None:
        result["lineage"] = dict(lineage)
    return result
