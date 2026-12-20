"""Bind legacy embedding hooks to narrow service contexts at the facade."""
from typing import Any
import sqlite3
from .embedding_job_context import (
    EmbeddingQueueContext, EmbeddingBatchContext, EmbeddingWorkerContext, EmbeddingJobContext)
from .embedding_queue_service import EmbeddingQueueService
from .embedding_batch import EmbeddingBatchService
from .embedding_jobs import EmbeddingJobService


def queue_service(vault):
    return EmbeddingQueueService(EmbeddingQueueContext(
        database_path=vault._retrieval_db_path(), model=vault._embedding_model,
        dimensions=vault._embedding_dimensions, lineage=vault._embedding_lineage,
        ensure_schema=vault._ensure_retrieval_schema, pending_count=vault._pending_embedding_count))


def batch_service(vault):
    return EmbeddingBatchService(EmbeddingBatchContext(
        root=vault.root, database_path=vault._retrieval_db_path(), model=vault._embedding_model,
        dimensions=vault._embedding_dimensions, lineage=vault._embedding_lineage,
        require_provider=vault._require_openai, client=vault._openai,
        ensure_schema=vault._ensure_retrieval_schema, refresh_status=vault.index_management.refresh_status,
        rebuild=vault.rebuild_retrieval_index, supersede=vault._supersede_obsolete_embedding_jobs,
        embed=vault._embed_text, failure_record=vault._embedding_failure_record,
        encode=vault._embedding_to_blob))


def job_service(vault):
    worker = EmbeddingWorkerContext(
        database_path=vault._retrieval_db_path(), require_provider=vault._require_openai,
        rebuild=vault.rebuild_retrieval_index, ensure_schema=vault._ensure_retrieval_schema,
        lineage=vault._embedding_lineage, model=vault._embedding_model,
        dimensions=vault._embedding_dimensions, supersede=vault._supersede_obsolete_embedding_jobs,
        reindex_pending=vault.reindex_pending_embeddings, queue_status=vault._embedding_queue_status)
    return EmbeddingJobService(EmbeddingJobContext(
        database_path=vault._retrieval_db_path(), provider_enabled=vault.openai_enabled,
        auto_mode=vault._auto_embedding_mode, auto_limit=vault._auto_embedding_limit,
        auto_sync=vault._auto_embedding_sync_enabled, reindex_pending=vault.reindex_pending_embeddings,
        enqueue=vault._enqueue_embedding_job, queue_status=vault._embedding_queue_status, worker=worker))

def _supersede_obsolete_embedding_jobs(conn: sqlite3.Connection, *, provider: str, space_id: str, model: str, dimensions: int) -> int:
    return EmbeddingQueueService.supersede(conn, provider=provider, space_id=space_id, model=model, dimensions=dimensions)

def _embedding_queue_status(self) -> dict[str, Any]:
    return queue_service(self).status()

def reindex_pending_embeddings(self, limit: int=25) -> dict[str, Any]:
    return batch_service(self).reindex_pending(limit)

def _maybe_auto_reindex_embeddings(self) -> dict[str, Any]:
    return job_service(self).maybe_auto()

def drain_embedding_queue(self, max_jobs: int=1) -> dict[str, Any]:
    return job_service(self).drain(max_jobs)

def reindex_embeddings(self) -> dict[str, Any]:
    return batch_service(self).reindex_all()

def _pending_embedding_count(self, conn: sqlite3.Connection, model: str, dimensions: int) -> int:
    return queue_service(self).pending_count(conn, model, dimensions)

def _enqueue_embedding_job(self, *, limit: int, reason: str) -> dict[str, Any]:
    return queue_service(self).enqueue(limit=limit, reason=reason)


# Legacy embedding storage wrappers.
def _chunk_embedding_count(self) -> int:
    return self.embedding_storage._chunk_embedding_count()


def _valid_chunk_embedding_count(self) -> int:
    return self.embedding_storage._valid_chunk_embedding_count()


def _load_embedding_cache(self) -> dict[str, Any]:
    return self.embedding_storage._load_embedding_cache()


def _write_embedding_cache(self, cache: dict[str, Any]) -> None:
    return self.embedding_storage._write_embedding_cache(cache)


def _embedding_to_blob(embedding: list[float]) -> bytes:
    from .embedding_storage import EmbeddingStorage
    return EmbeddingStorage._embedding_to_blob(embedding)


def _embedding_from_blob(blob: bytes, dimensions: int) -> list[float]:
    from .embedding_storage import EmbeddingStorage
    return EmbeddingStorage._embedding_from_blob(blob, dimensions)


def _ensure_embedding_schema(conn: sqlite3.Connection) -> None:
    from .embedding_storage import EmbeddingStorage
    return EmbeddingStorage._ensure_embedding_schema(conn)


def _create_embedding_schema(conn: sqlite3.Connection) -> None:
    from .embedding_storage import EmbeddingStorage
    return EmbeddingStorage._create_embedding_schema(conn)


def storage_service(self):
    from .embedding_storage import EmbeddingStorage, EmbeddingStorageContext
    return EmbeddingStorage(EmbeddingStorageContext(
        self._retrieval_db_path(), self._embedding_cache_path(),
        self._embedding_lineage, self._ensure_retrieval_schema,
        self._ensure_embedding_schema, self._embedding_to_blob, self._embedding_from_blob))
