"""Parsing, schema and graph dependencies of page-level index refresh."""
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from typing import Callable

from .memory_graph import MemoryGraph


@dataclass(frozen=True)
class RefreshContext:
    root: Path
    frontmatter: Callable[[str], dict | None]
    title: Callable[[list[str], Path], str]
    strip_frontmatter: Callable[[str], str]
    infer_page_type: Callable[[str], str]
    first_snippet: Callable[[str], str]
    append_chunks: Callable[..., int]
    fts_text: Callable[[dict], str]
    extract_entities: Callable[[str], list[dict]]
    entity_id: Callable[[str, str], str]
    ensure_schema: Callable[[sqlite3.Connection], None]
    memory_graph: Callable[[], MemoryGraph]
