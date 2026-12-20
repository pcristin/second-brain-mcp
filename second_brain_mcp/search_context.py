"""Explicit dependencies for source reads and local search."""
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from typing import Callable

from .memory_graph import MemoryGraph


@dataclass(frozen=True)
class SearchContext:
    root: Path
    database_path: Path
    read_snapshot: Callable[[], AbstractContextManager[int]]
    ensure_recovered: Callable[[], object]
    safe_path: Callable[[str], Path]
    search_terms: Callable[[str], list[str]]
    fts_query: Callable[[str], str]
    frontmatter: Callable[[str], dict | None]
    title: Callable[[list[str], Path], str]
    ensure_schema: Callable[[sqlite3.Connection], None]
    is_fresh: Callable[[sqlite3.Connection], bool]
    memory_graph: Callable[[], MemoryGraph]
