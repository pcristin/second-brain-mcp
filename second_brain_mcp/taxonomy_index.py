"""Derived, indexed subject metadata; canonical Markdown remains authoritative."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from .memory_taxonomy import taxonomy_metadata
from .temporal_selection import normalize_path_list


def ensure_taxonomy_schema(conn: sqlite3.Connection) -> None:
    conn.execute('''CREATE TABLE IF NOT EXISTS taxonomy_documents (
        path TEXT PRIMARY KEY, scope TEXT NOT NULL, metadata_json TEXT NOT NULL)''')
    conn.execute('''CREATE TABLE IF NOT EXISTS taxonomy_terms (
        term TEXT NOT NULL, path TEXT NOT NULL, PRIMARY KEY (term, path))''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_taxonomy_terms_path ON taxonomy_terms(path)')
    conn.execute('''CREATE TABLE IF NOT EXISTS taxonomy_links (
        source_path TEXT NOT NULL, target_path TEXT NOT NULL,
        PRIMARY KEY (source_path, target_path))''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_taxonomy_links_target ON taxonomy_links(target_path)')


def replace_taxonomy_document(conn: sqlite3.Connection, path: str, page: dict[str, Any] | None) -> None:
    conn.execute('DELETE FROM taxonomy_terms WHERE path = ?', (path,))
    conn.execute('DELETE FROM taxonomy_links WHERE source_path = ?', (path,))
    conn.execute('DELETE FROM taxonomy_documents WHERE path = ?', (path,))
    if page is None:
        return
    labels = taxonomy_metadata(page)
    fields = ('title', 'page_type', 'status', 'scope', 'trust_zone', 'valid_from',
              'valid_until', 'supersedes', 'superseded_by', 'snippet')
    metadata = {key: page.get(key, '') for key in fields}
    metadata.update(path=path, **labels)
    metadata['scope'] = str(page.get('scope') or 'global')
    conn.execute('INSERT INTO taxonomy_documents VALUES (?, ?, ?)',
                 (path, metadata['scope'], json.dumps(metadata, ensure_ascii=False)))
    links = {target for field in ('supersedes', 'superseded_by')
             for target in normalize_path_list(page.get(field))}
    conn.executemany('INSERT INTO taxonomy_links VALUES (?, ?)',
                     [(path, target) for target in sorted(links)])
    # Query aliases normalize to these labels. Indexing only declared labels
    # prevents incidental body words from becoming independent subject votes.
    conn.executemany('INSERT INTO taxonomy_terms VALUES (?, ?)',
                     [(term, path) for term in sorted(set(labels['categories'] + labels['tags']))])
