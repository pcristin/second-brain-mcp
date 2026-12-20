"""Identify the already indexed prefix of an edited Markdown page."""
import json
import sqlite3
from contextlib import closing


def indexed_prefixes(database, updates, fts_text):
    """Keep chunks only when their positions and every derived input match.

    The chunk identity binds path, heading, text and duplicate occurrence.
    Entity extraction also uses page type and title. Search may append taxonomy
    and lifecycle fields, and embeddings use their own versioned input hash.
    """
    prefixes = {}
    with closing(sqlite3.connect(database)) as conn:
        for path, (page, chunks, _text) in updates.items():
            if not chunks:
                continue
            row = conn.execute(
                "SELECT metadata_json FROM taxonomy_documents WHERE path = ?", (path,)
            ).fetchone()
            if row is None:
                continue
            try:
                previous = json.loads(row[0])
            except (TypeError, ValueError):
                continue
            if not isinstance(previous, dict):
                continue
            if (previous.get("title") != page["title"]
                    or previous.get("page_type") != page["page_type"]
                    or fts_text(previous) != fts_text(page)):
                continue

            old_chunks = conn.execute(
                """SELECT ordinal, chunk_id, embedding_hash FROM chunks
                   WHERE path = ? ORDER BY ordinal""", (path,)
            )
            for chunk, old in zip(chunks, old_chunks):
                if old != (chunk["ordinal"], chunk["chunk_id"], chunk["embedding_hash"]):
                    break
                prefixes[path] = chunk["ordinal"] + 1
    return prefixes


def remove_chunk_suffix(conn, path, prefix):
    # chunk_id is UNINDEXED in FTS5. Resolve rowids in one pass, never one
    # virtual table scan per removed chunk. A pure append needs no FTS pass.
    suffix = "SELECT chunk_id FROM chunks WHERE path = ? AND ordinal >= ?"
    args = (path, prefix)
    if conn.execute(suffix + " LIMIT 1", args).fetchone() is not None:
        rowids = conn.execute(f"SELECT rowid FROM chunk_fts WHERE chunk_id IN ({suffix})", args).fetchall()
        conn.executemany("DELETE FROM chunk_fts WHERE rowid = ?", rowids)
        if prefix:
            conn.execute(f"DELETE FROM entity_links WHERE path = ? AND chunk_id IN ({suffix})",
                         (path, *args))
        conn.execute("DELETE FROM chunks WHERE path = ? AND ordinal >= ?", args)
    if not prefix:
        conn.execute("DELETE FROM entity_links WHERE path = ?", (path,))
