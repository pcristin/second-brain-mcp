"""An exact SQLite snapshot of searchable graph edges for literal recall terms."""
from __future__ import annotations

from array import array
from bisect import bisect_right
from dataclasses import dataclass, field
import sqlite3
import sys
from threading import Lock


_lock = Lock()
_cached_key = None
_cached_rows = None
_MAX_BYTES = 16 * 1024 * 1024


def _install_version(conn):
    # These tables can change independently of the wiki generation. SQLite
    # triggers also observe old writers and roll back alongside their changes.
    conn.execute("SAVEPOINT graph_version_setup")
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS graph_recall_version (id INTEGER PRIMARY KEY, version BLOB NOT NULL)")
        conn.execute("INSERT OR IGNORE INTO graph_recall_version VALUES (1, randomblob(16))")
        for table in ("memory_edges", "memory_pages"):
            for event in ("INSERT", "UPDATE", "DELETE"):
                conn.execute(f"""CREATE TRIGGER IF NOT EXISTS graph_version_{table}_{event}
                             AFTER {event} ON {table} BEGIN
                             UPDATE graph_recall_version SET version=randomblob(16) WHERE id=1;
                             END""")
    except BaseException:
        conn.execute("ROLLBACK TO graph_version_setup")
        raise
    finally:
        conn.execute("RELEASE graph_version_setup")


def graph_rows(conn, path):
    global _cached_key, _cached_rows
    if not conn.execute("SELECT 1 FROM sqlite_schema WHERE name='graph_recall_version' AND type='table'").fetchone():
        try:
            _install_version(conn)
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", 0) & 255 == sqlite3.SQLITE_READONLY:
                return None
            raise
    conn.execute("BEGIN")
    version = conn.execute("SELECT version FROM graph_recall_version WHERE id=1").fetchone()
    if version is None:
        return None
    key = (path, version[0])
    with _lock:
        if key != _cached_key:
            _cached_rows = _load_edges(conn)
            _cached_key = key
        return _cached_rows


@dataclass
class GraphRows:
    names: bytearray = field(default_factory=bytearray)
    ends: array = field(default_factory=lambda: array("I"))
    edges: list = field(default_factory=list)

    def matches(self, term):
        # Native substring search skips nonmatching rows. NUL separates both
        # fields and rows and can never occur in the parsed ASCII terms.
        needle = term.encode("ascii")
        seen = set()
        offset = self.names.find(needle)
        while offset >= 0:
            index = bisect_right(self.ends, offset)
            path, title, confidence = self.edges[index]
            if (path, confidence) not in seen:
                seen.add((path, confidence))
                yield path, title, confidence
            offset = self.names.find(needle, self.ends[index])


def _load_edges(conn):
    rows = GraphRows()
    size = 0
    # Preserve the edge insertion order for each path so scores have exactly
    # the same floating-point addition order as the original DISTINCT query.
    for path, title, confidence, source, target, relation in conn.execute("""
        SELECT e.source_path, p.title, e.confidence, e.source_name, e.target_name, e.relation
        FROM memory_edges e JOIN memory_pages p ON p.source_path=e.source_path
        WHERE p.trust_zone IN ('protected', 'canonical', 'reviewed')
        ORDER BY e.source_path, e.rowid
    """):
        # SQLite LIKE folds ASCII and stops at a NUL in each individual field.
        names = b"\0".join(text.encode().partition(b"\0")[0] for text in (source, target, relation)).lower()
        row = (path, title, confidence)
        size += sys.getsizeof(row) + sum(map(sys.getsizeof, row)) + len(names) + 16
        if size > _MAX_BYTES:
            return None
        rows.names.extend(names)
        rows.names.append(0)
        rows.ends.append(len(rows.names))
        rows.edges.append(row)
    return rows
