"""Drain/reclaim jobs only while holding the OS-owned embedding worker lock."""
from contextlib import closing
from .embedding_job_context import EmbeddingWorkerContext
from datetime import datetime, timezone
import json
import sqlite3
from typing import Any
from . import embedding_queue
from .embedding_retry import decide_retry, recover_legacy_failures, result_failure


def drain_owned(context: EmbeddingWorkerContext, max_jobs: int) -> dict[str, Any]:
    context.require_provider()
    try:
        safe_max_jobs = int(max_jobs)
    except (TypeError, ValueError) as exc:
        raise ValueError("max_jobs must be an integer") from exc
    if safe_max_jobs < 1:
        raise ValueError("max_jobs must be positive")
    path = context.database_path
    if not path.exists():
        context.rebuild()
    jobs = []
    processed = 0
    lineage = context.lineage()
    with closing(sqlite3.connect(path)) as conn, conn:
        context.ensure_schema(conn)
        # Lock ownership proves no prior drainer is still publishing results.
        conn.execute("UPDATE embedding_jobs SET status='queued' WHERE status='running'")
        context.supersede(
            conn,
            provider=lineage.provider,
            space_id=lineage.space_id,
            model=context.model(),
            dimensions=context.dimensions(),
        )
        recover_legacy_failures(conn, lineage, context.model(), context.dimensions(), datetime.now(timezone.utc))
        rows = conn.execute(
            """
            SELECT id, job_limit, retry_count
            FROM embedding_jobs
            WHERE status = 'queued' OR (status = 'retry_wait' AND next_attempt_at <= ?)
            ORDER BY id
            LIMIT ?
            """,
            (datetime.now(timezone.utc).isoformat(), safe_max_jobs),
        ).fetchall()

    for job_id, job_limit, retry_count in rows:
        started_at = datetime.now(timezone.utc).isoformat()
        with closing(sqlite3.connect(path)) as conn, conn:
            context.ensure_schema(conn)
            conn.execute(
                """
                UPDATE embedding_jobs
                SET status = 'running', attempts = attempts + 1, updated_at = ?
                WHERE id = ? AND status IN ('queued', 'retry_wait')
                """,
                (started_at, job_id),
            )
            if conn.total_changes < 1:
                continue
        failure_exc = None
        try:
            result = context.reindex_pending(limit=int(job_limit))
        except Exception as exc:
            failure_exc = exc
            result = {}
            status, error = embedding_queue.batch_outcome(result, exc)
        else:
            status, error = embedding_queue.batch_outcome(result)
        finished = datetime.now(timezone.utc)
        finished_at = finished.isoformat()
        failure = result_failure(result, failure_exc)
        next_attempt_at, failure_code = "", ""
        if failure is not None:
            decision = decide_retry(failure, retry_count, finished)
            status, retry_count = decision.status, decision.failure_count
            next_attempt_at, failure_code = decision.next_attempt_at, decision.failure_code
        with closing(sqlite3.connect(path)) as conn, conn:
            context.ensure_schema(conn)
            if status == "retry_wait":
                # A save during an in-flight request may create a continuation.
                # Merge it into the waiting job without resetting backoff/budget.
                followups = conn.execute("""SELECT id, job_limit FROM embedding_jobs
                    WHERE id<>? AND status='queued' AND provider=? AND space_id=?
                    AND model=? AND dimensions=?""", (job_id, lineage.provider,
                    lineage.space_id, context.model(), context.dimensions())).fetchall()
                for followup_id, followup_limit in followups:
                    conn.execute("UPDATE embedding_jobs SET job_limit=max(job_limit, ?) WHERE id=?", (followup_limit, job_id))
                    conn.execute("UPDATE embedding_jobs SET status='done', updated_at=?, result_json=? WHERE id=?",
                        (finished_at, json.dumps({"continuation_job_id": job_id}), followup_id))
            if status == "queued":
                continuation_id = embedding_queue.queued_continuation_id(
                    conn,
                    job_id=int(job_id),
                    provider=lineage.provider,
                    space_id=lineage.space_id,
                    model=context.model(),
                    dimensions=context.dimensions(),
                )
                if continuation_id is not None:
                    result["continuation_job_id"] = continuation_id
                    status = "done"
            conn.execute(
                """
                UPDATE embedding_jobs
                SET status = ?, updated_at = ?, result_json = ?, error = ?,
                      retry_count = ?, next_attempt_at = ?, failure_code = ?, legacy_retry_checked = 1
                WHERE id = ?
                """,
                (status, finished_at, json.dumps(result, ensure_ascii=False, sort_keys=True), error, retry_count, next_attempt_at, failure_code, job_id),
            )
        processed += 1
        jobs.append({"id": int(job_id), "status": status, "result": result, "error": error, "next_attempt_at": next_attempt_at, "retry_count": retry_count, "failure_code": failure_code})
    return {"processed": processed, "jobs": jobs, "queue": context.queue_status()}
