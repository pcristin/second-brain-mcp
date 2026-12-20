"""Auto-refresh selection and worker lock admission with explicit ports."""
from dataclasses import dataclass
from typing import Any
from .embedding_job_context import EmbeddingJobContext


@dataclass(frozen=True)
class EmbeddingJobService:
    context: EmbeddingJobContext

    def maybe_auto(self) -> dict[str, Any]:
        mode = self.context.auto_mode()
        if mode == "local":
            try:
                result = self.context.reindex_pending(limit=self.context.auto_limit())
            except Exception as exc:
                return {"mode": mode, "ok": False, "sync": True, "error": str(exc)}
            return {"mode": mode, "ok": result.get("failed", 0) == 0, "sync": True, **result}
        if mode != "openai":
            return {"mode": mode, "ok": True, "skipped": "disabled"}
        if not self.context.provider_enabled:
            return {"mode": mode, "ok": True, "skipped": "openai_disabled"}
        limit = self.context.auto_limit()
        if self.context.auto_sync():
            try:
                result = self.context.reindex_pending(limit=limit)
            except Exception as exc:
                return {"mode": mode, "ok": False, "sync": True, "error": str(exc)}
            return {"mode": mode, "ok": result.get("failed", 0) == 0, "sync": True, **result}
        try:
            result = self.context.enqueue(limit=limit, reason="auto_write")
        except Exception as exc:
            return {"mode": mode, "ok": False, "error": str(exc)}
        return {"mode": mode, "ok": True, **result}


    def drain(self, max_jobs: int = 1) -> dict[str, Any]:
        from .embedding_worker_lock import embedding_drain_lock
        path = self.context.database_path
        path.parent.mkdir(parents=True, exist_ok=True)
        with embedding_drain_lock(path) as acquired:
            if not acquired:
                return {"processed": 0, "jobs": [], "queue": self.context.queue_status()}
            from .embedding_queue_worker import drain_owned
            return drain_owned(self.context.worker, max_jobs)
