"""Index projection dependencies and explicit lock/admission ownership."""
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from typing import Callable

from .memory_graph import MemoryGraph
from .vault_refresh import RetrievalPageRefresher


@dataclass(frozen=True)
class IndexRebuildContext:
    database_path: Path
    refresher: RetrievalPageRefresher
    ensure_schema: Callable[[sqlite3.Connection], None]
    fts_text: Callable[[dict], str]
    extract_entities: Callable[[str], list[dict]]
    entity_id: Callable[[str, str], str]
    memory_graph: Callable[[], MemoryGraph]


@dataclass(frozen=True)
class IndexManagementContext:
    root: Path
    database_path: Path
    read_snapshot: Callable[[], AbstractContextManager[int]]
    mutation: Callable[[], AbstractContextManager]
    thread_lock: AbstractContextManager
    read_index: Callable[..., AbstractContextManager]
    ensure_schema: Callable[[sqlite3.Connection], None]
    refresher: RetrievalPageRefresher
    index_generation: Callable[[], int]
    fingerprint: Callable[..., str]
    rebuild_snapshot: Callable[..., dict]
    rebuild_index: Callable[..., dict]
    refresh_changed: Callable[..., dict]
