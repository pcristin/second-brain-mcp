"""Full retrieval projection rebuild with explicit parsing and graph ports."""
from __future__ import annotations
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import sqlite3
from typing import Any
from .index_context import IndexRebuildContext
from .trust_policy import TrustZone
from .taxonomy_index import replace_taxonomy_document
from .vault_support import RETRIEVAL_DB_REL, RETRIEVAL_CHUNK_ID_VERSION, RETRIEVAL_POLICY_VERSION


@dataclass(frozen=True)
class IndexRebuildService:
    context: IndexRebuildContext

    def rebuild_snapshot(
        self,
        *,
        page_hashes: dict[str, str],
        page_texts: dict[str, str],
        generation: int,
    ) -> dict[str, Any]:
        path = self.context.database_path
        path.parent.mkdir(parents=True, exist_ok=True)
        refresher = self.context.refresher
        retracted_paths = refresher.retracted_paths(page_texts)
        chunks = []
        pages = {}
        for rel_path, page_text in sorted(page_texts.items()):
            _page, page_chunks = refresher.parse_page(rel_path, page_text)
            chunks.extend(page_chunks)
            if _page is not None:
                pages[rel_path] = _page
        documents: dict[str, dict[str, Any]] = {}
        entities: dict[str, dict[str, str]] = {}
        entity_links: list[tuple[str, str, str, str, str, float]] = []
        now = datetime.now(timezone.utc).isoformat()
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("PRAGMA secure_delete = ON")
            self.context.ensure_schema(conn)
            conn.execute("DROP TABLE chunk_fts")
            conn.execute(
                """
                CREATE VIRTUAL TABLE chunk_fts
                USING fts5(chunk_id UNINDEXED, title, heading, text)
                """
            )
            conn.execute("DELETE FROM entity_links")
            conn.execute("DELETE FROM entities")
            conn.execute("DELETE FROM chunks")
            conn.execute("DELETE FROM documents")
            conn.execute("DELETE FROM taxonomy_terms")
            conn.execute("DELETE FROM taxonomy_links")
            conn.execute("DELETE FROM taxonomy_documents")
            for rel_path, page in pages.items():
                replace_taxonomy_document(conn, rel_path, page)
            for chunk in chunks:
                existing = documents.get(chunk["path"])
                if existing is None:
                    documents[chunk["path"]] = {**chunk, "content_hashes": [chunk["content_hash"]]}
                else:
                    existing["content_hashes"].append(chunk["content_hash"])
            conn.executemany(
                """
                INSERT INTO documents (
                    path, title, page_type, status, privacy, content_hash, updated_at,
                    valid_from, valid_until, supersedes, superseded_by, trust_zone
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        rel_path,
                        document["title"],
                        document["page_type"],
                        document["status"],
                        document["privacy"],
                        hashlib.sha256("|".join(document["content_hashes"]).encode("utf-8")).hexdigest(),
                        now,
                        document.get("valid_from", ""),
                        document.get("valid_until", ""),
                        document.get("supersedes", ""),
                        document.get("superseded_by", ""),
                        document.get("trust_zone", TrustZone.CANONICAL.value),
                    )
                    for rel_path, document in sorted(documents.items())
                ],
            )
            conn.executemany(
                """
                INSERT INTO chunks (chunk_id, path, ordinal, heading, text, content_hash, embedding_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        chunk["chunk_id"],
                        chunk["path"],
                        chunk["ordinal"],
                        chunk["heading"],
                        chunk["text"],
                        chunk["content_hash"],
                        chunk["embedding_hash"],
                    )
                    for chunk in chunks
                ],
            )
            conn.executemany(
                "INSERT INTO chunk_fts (chunk_id, title, heading, text) VALUES (?, ?, ?, ?)",
                [
                    (
                        chunk["chunk_id"],
                        chunk["title"],
                        chunk["heading"],
                        self.context.fts_text(chunk),
                    )
                    for chunk in chunks
                ],
            )
            for chunk in chunks:
                searchable_text = "\n".join(
                    [
                        chunk["title"],
                        chunk["heading"],
                        chunk["page_type"],
                        chunk["text"],
                    ]
                )
                for entity in self.context.extract_entities(searchable_text):
                    entity_id = self.context.entity_id(entity["kind"], entity["canonical_name"])
                    entities.setdefault(entity_id, {"entity_id": entity_id, **entity})
                    link_id = hashlib.sha256(
                        f"{entity_id}|{chunk['path']}|{chunk['chunk_id']}|chunk".encode("utf-8")
                    ).hexdigest()
                    entity_links.append((link_id, entity_id, chunk["path"], chunk["chunk_id"], "chunk", 1.0))
            conn.executemany(
                """
                INSERT OR IGNORE INTO entities (entity_id, kind, canonical_name)
                VALUES (?, ?, ?)
                """,
                [
                    (entity["entity_id"], entity["kind"], entity["canonical_name"])
                    for entity in sorted(entities.values(), key=lambda item: item["entity_id"])
                ],
            )
            conn.executemany(
                """
                INSERT OR IGNORE INTO entity_links (link_id, entity_id, path, chunk_id, source, confidence)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                entity_links,
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO chunk_embeddings (
                    chunk_id, content_hash, provider, space_id, model,
                    dimensions, embedding_blob, updated_at
                )
                SELECT chunks.chunk_id,
                       legacy.content_hash,
                       legacy.provider,
                       legacy.space_id,
                       legacy.model,
                       legacy.dimensions,
                       legacy.embedding_blob,
                       legacy.updated_at
                FROM chunks
                JOIN chunk_embeddings AS legacy
                  ON legacy.content_hash = chunks.embedding_hash
                WHERE legacy.chunk_id NOT IN (SELECT chunk_id FROM chunks)
                """
            )
            conn.execute("DELETE FROM chunk_embeddings WHERE chunk_id NOT IN (SELECT chunk_id FROM chunks)")
            conn.executemany(
                "INSERT OR REPLACE INTO index_metadata (key, value) VALUES (?, ?)",
                (
                    ("wiki_fingerprint", refresher.fingerprint(page_hashes)),
                    ("wiki_page_hashes", refresher.encode_manifest(page_hashes)),
                    ("chunk_identity_version", RETRIEVAL_CHUNK_ID_VERSION),
                    ("retrieval_policy_version", RETRIEVAL_POLICY_VERSION),
                    ("index_generation", str(generation - 1)),
                    ("refresh_state", "updating"),
                ),
            )
        graph_status = self.context.memory_graph().rebuild()
        refresher.finish_full_rebuild(page_texts)
        if retracted_paths:
            graph_status["pages"] = max(0, int(graph_status.get("pages", 0)) - len(retracted_paths))
        with closing(sqlite3.connect(path)) as conn, conn:
            self.context.ensure_schema(conn)
            conn.executemany(
                "INSERT OR REPLACE INTO index_metadata (key, value) VALUES (?, ?)",
                (("index_generation", str(generation)), ("refresh_state", "ready")),
            )
        return {
            "cache_path": RETRIEVAL_DB_REL,
            "documents": len(documents),
            "chunks": len(chunks),
            "entities": len(entities),
            "entity_links": len(entity_links),
            "memory_graph": graph_status,
        }
