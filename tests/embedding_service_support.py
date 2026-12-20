"""Wire real index/queue/batch services without constructing a Vault."""
from second_brain_mcp.embedding_job_context import (
    EmbeddingQueueContext, EmbeddingBatchContext, EmbeddingWorkerContext, EmbeddingJobContext)
from second_brain_mcp.embedding_queue_service import EmbeddingQueueService
from second_brain_mcp.embedding_batch import EmbeddingBatchService
from second_brain_mcp.embedding_jobs import EmbeddingJobService
from second_brain_mcp.embedding_lineage import EmbeddingLineage
from second_brain_mcp.embedding_retry import classify_failure
from second_brain_mcp.retrieval import embedding_to_blob
from second_brain_mcp.retrieval_schema import RetrievalSchema
from tests.search_index_service_support import standalone_index


def services(root, embed):
    index = standalone_index(root)
    database = index.context.database_path
    lineage = lambda: EmbeddingLineage(provider='fixture', space_id='fixture-v1', model='fixture', dimensions=2)
    model, dimensions = lambda: 'fixture', lambda: 2
    queue = EmbeddingQueueService(EmbeddingQueueContext(
        database_path=database, model=model, dimensions=dimensions,
        lineage=lineage, ensure_schema=RetrievalSchema.ensure))
    def failure(chunk_id, path, heading, exc):
        value = classify_failure(exc)
        return dict(chunk_id=chunk_id, path=path, heading=heading, error=type(exc).__name__,
                    failure_code=value.code, retryable=value.retryable,
                    retry_after_seconds=value.retry_after_seconds)
    batch = EmbeddingBatchService(EmbeddingBatchContext(
        root=root, database_path=database, model=model, dimensions=dimensions,
        lineage=lineage, require_provider=lambda: None, client=lambda: object(),
        ensure_schema=RetrievalSchema.ensure, refresh_status=index.refresh_status, rebuild=index.rebuild,
        supersede=queue.supersede, embed=embed, failure_record=failure, encode=embedding_to_blob))
    worker = EmbeddingWorkerContext(
        database_path=database, require_provider=lambda: None, rebuild=index.rebuild,
        ensure_schema=RetrievalSchema.ensure, lineage=lineage, model=model,
        dimensions=dimensions, supersede=queue.supersede,
        reindex_pending=batch.reindex_pending, queue_status=queue.status)
    jobs = EmbeddingJobService(EmbeddingJobContext(
        database_path=database, provider_enabled=True, auto_mode=lambda: 'openai',
        auto_limit=lambda: 1, auto_sync=lambda: False, reindex_pending=batch.reindex_pending,
        enqueue=queue.enqueue, queue_status=queue.status, worker=worker))
    return index, queue, batch, jobs
