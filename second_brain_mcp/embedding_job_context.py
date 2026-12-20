"""Explicit dependencies for embedding queue, batch and worker orchestration."""
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from typing import Any, Callable
from .embedding_lineage import EmbeddingLineage


@dataclass(frozen=True)
class EmbeddingQueueContext:
    database_path: Path
    model: Callable[[], str]
    dimensions: Callable[[], int]
    lineage: Callable[[], EmbeddingLineage]
    ensure_schema: Callable[[sqlite3.Connection], None]
    pending_count: Callable[[sqlite3.Connection, str, int], int] | None = None


@dataclass(frozen=True)
class EmbeddingBatchContext:
    root: Path
    database_path: Path
    model: Callable[[], str]
    dimensions: Callable[[], int]
    lineage: Callable[[], EmbeddingLineage]
    require_provider: Callable[[], None]
    client: Callable[[], Any]
    ensure_schema: Callable[[sqlite3.Connection], None]
    refresh_status: Callable[[], str | None]
    rebuild: Callable[[], dict]
    supersede: Callable[..., int]
    embed: Callable[[Any, str, str, int], list[float]]
    failure_record: Callable[[str, str, str, Exception], dict]
    encode: Callable[[list[float]], bytes]


@dataclass(frozen=True)
class EmbeddingWorkerContext:
    database_path: Path
    require_provider: Callable[[], None]
    rebuild: Callable[[], dict]
    ensure_schema: Callable[[sqlite3.Connection], None]
    lineage: Callable[[], EmbeddingLineage]
    model: Callable[[], str]
    dimensions: Callable[[], int]
    supersede: Callable[..., int]
    reindex_pending: Callable[..., dict]
    queue_status: Callable[[], dict]


@dataclass(frozen=True)
class EmbeddingJobContext:
    database_path: Path
    provider_enabled: bool
    auto_mode: Callable[[], str]
    auto_limit: Callable[[], int]
    auto_sync: Callable[[], bool]
    reindex_pending: Callable[..., dict]
    enqueue: Callable[..., dict]
    queue_status: Callable[[], dict]
    worker: EmbeddingWorkerContext
