"""Share an exact, committed SQLite vector corpus across unfiltered queries."""
from __future__ import annotations

import sqlite3
import sys
from threading import Lock

_lock = Lock()
_cached_key = None
_cached_rows = None
_cached_payload_key = None
_MAX_BYTES = 80 * 1024 * 1024


class VersionedVectors:
    """Materialize matrix and norms once, after the SQLite reader is closed."""
    def __init__(self, rows, dimensions, keys=(), previous=None, indices=None):
        self._positions = {key: i for i, key in enumerate(keys)}
        self._previous = previous
        self._indices = indices
        self._rows = rows
        self._dimensions = dimensions
        self._packed = None
        self._lock = Lock()

    def project(self, rows, keys):
        # Only share a fully constructed matrix. A concurrent first reader
        # may still be preparing it outside its SQLite transaction.
        packed = self._packed
        if packed is None or len(rows) < 32:
            return None
        try:
            indices = [self._positions[key] for key in keys]
        except KeyError:
            # A previously hidden embedding can rejoin after a direct chunk edit.
            return None
        return VersionedVectors(rows, self._dimensions, keys, packed, indices)

    def prepared(self):
        from .semantic_vectors import PackedEmbeddingRows

        with self._lock:
            if self._packed is None:
                if self._previous is None:
                    self._packed = PackedEmbeddingRows(self._rows, self._dimensions)
                else:
                    self._packed = PackedEmbeddingRows.from_projection(
                        self._rows, self._previous, self._indices)
                    self._previous = self._indices = None
                self._rows = None
            return self._packed


def _install_version(conn):
    # Other processes (including older workers) may publish or replace vectors
    # without changing the wiki generation. Version the actual joined tables.
    conn.execute("SAVEPOINT semantic_version_setup")
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS semantic_corpus_version (id INTEGER PRIMARY KEY, version BLOB NOT NULL)")
        conn.execute("INSERT OR REPLACE INTO semantic_corpus_version VALUES (1, randomblob(16))")
        for table in ("chunks", "documents", "chunk_embeddings"):
            for event in ("INSERT", "DELETE", "UPDATE"):
                conn.execute(f"""CREATE TRIGGER IF NOT EXISTS semantic_version_{table}_{event}
                                 AFTER {event} ON {table} BEGIN
                                 UPDATE semantic_corpus_version SET version=randomblob(16) WHERE id=1;
                                 END""")
        # A delete can only remove vector identities. A fresh joined projection
        # checks membership before reusing any surviving immutable payload.
        conn.execute("INSERT OR REPLACE INTO semantic_corpus_version VALUES (2, randomblob(16))")
        for event in ("INSERT", "UPDATE"):
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS semantic_payload_{event}
                             AFTER {event} ON chunk_embeddings BEGIN
                             UPDATE semantic_corpus_version SET version=randomblob(16) WHERE id=2;
                             END""")
    except BaseException:
        conn.execute("ROLLBACK TO semantic_version_setup")
        raise
    finally:
        conn.execute("RELEASE semantic_version_setup")


def corpus_rows(conn, path, lineage, load, *, packed_dimensions=None, keyed=False):
    global _cached_key, _cached_rows, _cached_payload_key
    # Existing read-only indices can still serve the uncached query.
    if not conn.execute("SELECT 1 FROM sqlite_schema WHERE type='trigger' AND name='semantic_payload_UPDATE'").fetchone():
        try:
            _install_version(conn)
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", 0) & 255 == sqlite3.SQLITE_READONLY:
                return load()
            raise
    if not conn.in_transaction:
        conn.execute("BEGIN")
    versions = dict(conn.execute("SELECT id,version FROM semantic_corpus_version WHERE id IN (1,2)"))
    if 1 not in versions:
        return load()
    key = (path, lineage, versions[1], packed_dimensions, keyed)
    payload_key = (path, lineage, versions.get(2), packed_dimensions)
    # The version and vectors must come from the same SQLite snapshot. Only
    # one reader materializes a given corpus. Scoring owns no connection/lock.
    with _lock:
        if key == _cached_key:
            return _cached_rows
        if (keyed and 2 in versions and payload_key == _cached_payload_key
                and isinstance(_cached_rows, VersionedVectors)):
            projection = load(projection=True)
            keys = [row[4] for row in projection]
            # Count packed bytes and per-vector view, index, norm and map
            # overhead in addition to the projected metadata and chunk ids.
            size = _size(projection) + len(keys) * (packed_dimensions * 4 + 352)
            if size <= _MAX_BYTES:
                projected = _cached_rows.project(projection, keys)
                if projected is not None:
                    _cached_key, _cached_rows = key, projected
                    return projected

        keys = ()
        if keyed:
            keyed_rows = load(keyed=True)
            keys = [row[-1] for row in keyed_rows]
            rows = [row[:-1] for row in keyed_rows]
            del keyed_rows
        else:
            rows = load()
        size = _size(rows)
        if packed_dimensions and len(rows) >= 32:
            packed_size = size + 256 * len(rows) + sum(sys.getsizeof(k) + 96 for k in keys)
            if packed_size <= _MAX_BYTES:
                rows = VersionedVectors(rows, packed_dimensions, keys)
        if size <= _MAX_BYTES:
            _cached_key, _cached_rows, _cached_payload_key = key, rows, payload_key
        else:
            _cached_key = _cached_rows = _cached_payload_key = None
        return rows


def _size(rows):
    return sys.getsizeof(rows) + sum(sys.getsizeof(row) + sum(map(sys.getsizeof, row)) for row in rows)
