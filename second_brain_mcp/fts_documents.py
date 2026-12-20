"""Select each document's strongest passage from the FTS5 rank cursor."""


def best_documents(conn, expression, scope_filter, limit):
    # FTS5 produces bm25 order directly. Include every tie at the cutoff
    # so path ordering and the earliest equally strong passage remain exact.
    cursor = conn.execute(
        f"""SELECT chunks.path, documents.title, chunks.ordinal, chunk_fts.rank
            FROM chunk_fts
            JOIN chunks ON chunks.chunk_id = chunk_fts.chunk_id
            JOIN documents ON documents.path = chunks.path
            WHERE chunk_fts MATCH ? AND chunk_fts.rank MATCH 'bm25()'
              AND documents.trust_zone IN ('protected', 'canonical', 'reviewed')
              {scope_filter}
            ORDER BY chunk_fts.rank""",
        (expression,),
    )
    selected = {}
    cutoff = None
    last_path = None
    try:
        for row in cursor:
            path, _, ordinal, rank = row
            if cutoff is not None and rank > cutoff:
                break
            previous = selected.get(path)
            if previous is not None:
                if rank == previous[3] and ordinal < previous[2]:
                    selected[path] = row
                continue
            if cutoff is not None:
                if path >= last_path:
                    continue
                del selected[last_path]
            selected[path] = row
            if len(selected) == limit:
                cutoff = rank
                last_path = max(item[0] for item in selected.values() if item[3] == cutoff)
    finally:
        cursor.close()
    return sorted(selected.values(), key=lambda row: (row[3], row[0]))
