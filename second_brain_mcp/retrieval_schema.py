"""Retrieval schema migrations on a caller-owned SQLite connection."""
import sqlite3
from .embedding_lineage import LEGACY_PROVIDER, LEGACY_SPACE_ID
from .query_cache import QueryEmbeddingCache
from .taxonomy_index import ensure_taxonomy_schema


class RetrievalSchema:
    @staticmethod
    def ensure(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS documents (
                path TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                page_type TEXT NOT NULL,
                status TEXT NOT NULL,
                privacy TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                valid_from TEXT NOT NULL DEFAULT '',
                valid_until TEXT NOT NULL DEFAULT '',
                supersedes TEXT NOT NULL DEFAULT '',
                superseded_by TEXT NOT NULL DEFAULT '',
                trust_zone TEXT NOT NULL DEFAULT 'canonical'
            )
            """
        )
        document_columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(documents)").fetchall()
        }
        for column in (
            "valid_from",
            "valid_until",
            "supersedes",
            "superseded_by",
            "trust_zone",
        ):
            if column not in document_columns:
                default = "'canonical'" if column == "trust_zone" else "''"
                conn.execute(
                    f"ALTER TABLE documents ADD COLUMN {column} "
                    f"TEXT NOT NULL DEFAULT {default}"
                )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chunks (
                chunk_id TEXT PRIMARY KEY,
                path TEXT NOT NULL,
                ordinal INTEGER NOT NULL,
                heading TEXT NOT NULL,
                text TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                embedding_hash TEXT NOT NULL DEFAULT ''
            )
            """
        )
        chunk_columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(chunks)").fetchall()
        }
        if "embedding_hash" not in chunk_columns:
            conn.execute("ALTER TABLE chunks ADD COLUMN embedding_hash TEXT NOT NULL DEFAULT ''")
        RetrievalSchema.ensure_chunk_embeddings(conn)
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts
            USING fts5(chunk_id UNINDEXED, title, heading, text)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS entities (
                entity_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                canonical_name TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS entity_links (
                link_id TEXT PRIMARY KEY,
                entity_id TEXT NOT NULL,
                path TEXT NOT NULL,
                chunk_id TEXT,
                source TEXT NOT NULL,
                confidence REAL NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS index_metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS embedding_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                status TEXT NOT NULL,
                reason TEXT NOT NULL,
                job_limit INTEGER NOT NULL,
                provider TEXT NOT NULL,
                space_id TEXT NOT NULL,
                model TEXT NOT NULL,
                dimensions INTEGER NOT NULL,
                pending_before INTEGER NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                result_json TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT ''
            )
            """
        )
        job_columns = {
            row[1]
            for row in conn.execute(
                "PRAGMA table_info(embedding_jobs)"
            ).fetchall()
        }
        for column, declaration in (
            ("retry_count", "INTEGER NOT NULL DEFAULT 0"),
            ("next_attempt_at", "TEXT NOT NULL DEFAULT ''"),
            ("failure_code", "TEXT NOT NULL DEFAULT ''"),
            ("legacy_retry_checked", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if column not in job_columns:
                conn.execute(f"ALTER TABLE embedding_jobs ADD COLUMN {column} {declaration}")
        if "provider" not in job_columns:
            conn.execute(
                "ALTER TABLE embedding_jobs ADD COLUMN "
                "provider TEXT NOT NULL DEFAULT 'legacy'"
            )
        if "space_id" not in job_columns:
            conn.execute(
                "ALTER TABLE embedding_jobs ADD COLUMN "
                "space_id TEXT NOT NULL DEFAULT 'legacy-unknown'"
            )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_path ON chunks(path)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_identity_hash ON chunks(chunk_id, embedding_hash)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_vector_identity_hash ON chunk_embeddings(chunk_id, content_hash)")
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_chunk_embeddings_lineage
            ON chunk_embeddings(provider, space_id, model, dimensions)
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_entities_name ON entities(canonical_name)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_entity_links_entity ON entity_links(entity_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_entity_links_path ON entity_links(path)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_embedding_jobs_status ON embedding_jobs(status, id)")
        QueryEmbeddingCache.ensure_schema(conn)
        ensure_taxonomy_schema(conn)


    @staticmethod
    def ensure_chunk_embeddings(conn: sqlite3.Connection) -> None:
        columns = {
            row[1]
            for row in conn.execute(
                "PRAGMA table_info(chunk_embeddings)"
            ).fetchall()
        }
        if columns and not {"provider", "space_id"}.issubset(columns):
            conn.execute(
                "ALTER TABLE chunk_embeddings RENAME TO chunk_embeddings_legacy"
            )
            RetrievalSchema.create_chunk_embeddings(conn)
            conn.execute(
                """
                INSERT INTO chunk_embeddings (
                    chunk_id, content_hash, provider, space_id, model,
                    dimensions, embedding_blob, updated_at
                )
                SELECT chunk_id, content_hash, ?, ?, model, dimensions,
                       embedding_blob, updated_at
                FROM chunk_embeddings_legacy
                """,
                (LEGACY_PROVIDER, LEGACY_SPACE_ID),
            )
            conn.execute("DROP TABLE chunk_embeddings_legacy")
            return
        RetrievalSchema.create_chunk_embeddings(conn)


    @staticmethod
    def create_chunk_embeddings(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chunk_embeddings (
                chunk_id TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                provider TEXT NOT NULL,
                space_id TEXT NOT NULL,
                model TEXT NOT NULL,
                dimensions INTEGER NOT NULL,
                embedding_blob BLOB NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (
                    chunk_id, provider, space_id, model, dimensions
                )
            )
            """
        )
