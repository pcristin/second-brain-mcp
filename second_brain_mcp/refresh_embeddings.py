"""Repair only changed vector identities within an index-refresh transaction."""


def reconcile_embeddings(conn):
    # Read the small identity indexes. A table scan here fetches pages holding
    # vector payloads even on a clean append; deployed databases are mostly blobs.
    conn.execute("""CREATE TEMP TABLE stale_projection_vectors AS
        SELECT vector.rowid AS id, chunk.chunk_id IS NULL AS orphan
        FROM chunk_embeddings AS vector INDEXED BY idx_vector_identity_hash
        LEFT JOIN chunks AS chunk INDEXED BY idx_chunks_identity_hash
          ON chunk.chunk_id = vector.chunk_id
        WHERE chunk.chunk_id IS NULL OR chunk.embedding_hash != vector.content_hash""")
    if conn.execute("SELECT 1 FROM stale_projection_vectors LIMIT 1").fetchone() is None:
        return
    conn.execute("""INSERT OR IGNORE INTO chunk_embeddings (
            chunk_id, content_hash, provider, space_id, model,
            dimensions, embedding_blob, updated_at)
        SELECT chunk.chunk_id, legacy.content_hash, legacy.provider, legacy.space_id,
               legacy.model, legacy.dimensions, legacy.embedding_blob, legacy.updated_at
        FROM chunk_embeddings AS legacy
        JOIN chunks AS chunk ON chunk.embedding_hash = legacy.content_hash
        WHERE legacy.rowid IN (SELECT id FROM stale_projection_vectors WHERE orphan)""")
    conn.execute("DELETE FROM chunk_embeddings WHERE rowid IN (SELECT id FROM stale_projection_vectors)")
