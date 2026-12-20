"""SQLite persistence/query layer for derived structured memory."""
from __future__ import annotations
from contextlib import closing
import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any
from .claim_models import PageIntelligence, effective_claim_status
from .entity_resolution import normalize_entity_key
from .claim_projection_delta import changed_entities, graph_additions
from .claim_conflicts import indexed_contradiction_candidates

class ClaimStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
    def ensure_schema(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as conn:
            self.ensure_schema_on(conn)

    @staticmethod
    def ensure_schema_on(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS memory_claims (
                claim_id TEXT PRIMARY KEY,
                subject TEXT NOT NULL,
                relation TEXT NOT NULL,
                value TEXT NOT NULL,
                confidence REAL NOT NULL,
                valid_from TEXT NOT NULL,
                valid_until TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                scope TEXT NOT NULL,
                status TEXT NOT NULL,
                source_path TEXT NOT NULL,
                extraction_activity TEXT NOT NULL,
                extraction_model TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_memory_claims_subject_relation
            ON memory_claims(subject, relation);
            CREATE INDEX IF NOT EXISTS idx_memory_claims_source
            ON memory_claims(source_path);
            CREATE TABLE IF NOT EXISTS claim_provenance (
                claim_id TEXT PRIMARY KEY,
                source_path TEXT NOT NULL,
                source_uri_hash TEXT NOT NULL,
                speaker TEXT NOT NULL,
                speaker_role TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                lineage_parent TEXT NOT NULL,
                extraction_activity TEXT NOT NULL,
                extraction_model TEXT NOT NULL,
                observed_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_entities (
                entity_id TEXT PRIMARY KEY,
                canonical_name TEXT NOT NULL,
                kind TEXT NOT NULL,
                normalized_key TEXT NOT NULL,
                protected INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_memory_entities_key
            ON memory_entities(normalized_key);
            CREATE TABLE IF NOT EXISTS entity_aliases (
                alias_key TEXT NOT NULL,
                entity_id TEXT NOT NULL,
                source_path TEXT NOT NULL,
                confidence REAL NOT NULL,
                PRIMARY KEY(alias_key, entity_id, source_path)
            );
            CREATE TABLE IF NOT EXISTS memory_edges (
                edge_id TEXT PRIMARY KEY,
                source_entity_id TEXT NOT NULL,
                relation TEXT NOT NULL,
                target_entity_id TEXT NOT NULL,
                source_name TEXT NOT NULL,
                target_name TEXT NOT NULL,
                source_path TEXT NOT NULL,
                claim_id TEXT NOT NULL,
                confidence REAL NOT NULL,
                trust_zone TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_memory_edges_page ON memory_edges(source_path);
            CREATE INDEX IF NOT EXISTS idx_entity_aliases_page ON entity_aliases(source_path);
            CREATE INDEX IF NOT EXISTS idx_memory_edges_source
            ON memory_edges(source_entity_id, relation);
            CREATE INDEX IF NOT EXISTS idx_memory_edges_target
            ON memory_edges(target_entity_id, relation);
            CREATE TABLE IF NOT EXISTS memory_pages (
                source_path TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                trust_zone TEXT NOT NULL,
                retention TEXT NOT NULL,
                content_hash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_lifecycle_events (
                event_id TEXT PRIMARY KEY,
                source_path TEXT NOT NULL,
                action TEXT NOT NULL,
                reason_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                target_path TEXT NOT NULL,
                metadata_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_tombstones (
                path_hash TEXT PRIMARY KEY,
                content_hash TEXT NOT NULL,
                reason_hash TEXT NOT NULL,
                deleted_at TEXT NOT NULL,
                page_type TEXT NOT NULL,
                protected INTEGER NOT NULL
            );
            """
        )

    def replace_page(self, intelligence: PageIntelligence) -> None:
        self.replace_pages({intelligence.path: intelligence})

    def replace_pages(self, updates: dict[str, PageIntelligence | None]) -> None:
        """Publish the changed pages and prune orphan entities in one transaction."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            self.ensure_schema_on(conn)
            conn.execute("BEGIN IMMEDIATE")
            self.replace_pages_on(conn, updates)

    def replace_pages_on(self, conn, updates):
        additions = []
        removed = False
        for path, page in updates.items():
            delta = graph_additions(conn, page) if page is not None else None
            if delta is None:
                self._delete_page_rows(conn, path)
                removed = True
            if page is not None:
                additions.append(delta if delta is not None else page)
        if removed:
            self._prune_orphan_entities(conn)
        for page in additions:
            self._insert_page_rows(conn, changed_entities(conn, page))

    @staticmethod
    def _insert_page_rows(conn: sqlite3.Connection, intelligence: PageIntelligence) -> None:
        conn.execute(
            """
            INSERT OR REPLACE INTO memory_pages(
                source_path, title, trust_zone, retention, content_hash
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                intelligence.path,
                intelligence.title,
                intelligence.trust_zone,
                intelligence.retention,
                intelligence.content_hash,
            ),
        )
        conn.executemany(
            """
            INSERT OR REPLACE INTO memory_claims VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            [
                (
                    claim.claim_id,
                    claim.subject,
                    claim.relation,
                    claim.value,
                    claim.confidence,
                    claim.valid_from,
                    claim.valid_until,
                    claim.observed_at,
                    claim.scope,
                    claim.status,
                    claim.source_path,
                    claim.extraction_activity,
                    claim.extraction_model,
                )
                for claim in intelligence.claims
            ],
        )
        conn.executemany(
            """
            INSERT OR REPLACE INTO claim_provenance VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            [
                (
                    value.claim_id,
                    value.source_path,
                    value.source_uri_hash,
                    value.speaker,
                    value.speaker_role,
                    value.content_hash,
                    value.lineage_parent,
                    value.extraction_activity,
                    value.extraction_model,
                    value.observed_at,
                )
                for value in intelligence.provenance.values()
            ],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO memory_entities VALUES (?, ?, ?, ?, ?)",
            [
                (
                    entity.entity_id,
                    entity.canonical_name,
                    entity.kind,
                    entity.normalized_key,
                    int(entity.protected),
                )
                for entity in intelligence.entities
            ],
        )
        conn.executemany(
            """
            INSERT OR REPLACE INTO entity_aliases(
                alias_key, entity_id, source_path, confidence
            ) VALUES (?, ?, ?, ?)
            """,
            [
                (alias, entity_id, intelligence.path, confidence)
                for alias, entity_id, confidence in intelligence.aliases
            ],
        )
        conn.executemany(
            """
            INSERT OR REPLACE INTO memory_edges VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            [
                (
                    edge.edge_id,
                    edge.source_entity_id,
                    edge.relation,
                    edge.target_entity_id,
                    edge.source_name,
                    edge.target_name,
                    edge.source_path,
                    edge.claim_id,
                    edge.confidence,
                    edge.trust_zone,
                )
                for edge in intelligence.relationships
            ],
        )

    def prune_pages(self, active_paths: set[str]) -> None:
        self.ensure_schema()
        with sqlite3.connect(self.path) as conn:
            existing = {
                str(row[0])
                for row in conn.execute(
                    "SELECT source_path FROM memory_pages"
                )
            }
            removed_paths = existing - active_paths
            for path in sorted(removed_paths):
                self._delete_page_rows(conn, path)
            if removed_paths:
                self._prune_orphan_entities(conn)

    @staticmethod
    def _delete_page_rows(conn: sqlite3.Connection, path: str) -> None:
        claim_ids = [
            row[0]
            for row in conn.execute(
                "SELECT claim_id FROM memory_claims WHERE source_path = ?",
                (path,),
            )
        ]
        conn.execute("DELETE FROM memory_claims WHERE source_path = ?", (path,))
        conn.execute("DELETE FROM memory_edges WHERE source_path = ?", (path,))
        conn.execute("DELETE FROM entity_aliases WHERE source_path = ?", (path,))
        conn.execute("DELETE FROM memory_pages WHERE source_path = ?", (path,))
        if claim_ids:
            conn.executemany(
                "DELETE FROM claim_provenance WHERE claim_id = ?",
                [(claim_id,) for claim_id in claim_ids],
            )

    @staticmethod
    def _prune_orphan_entities(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            DELETE FROM memory_entities
            WHERE entity_id NOT IN (
                SELECT source_entity_id FROM memory_edges
                UNION SELECT target_entity_id FROM memory_edges
                UNION SELECT entity_id FROM entity_aliases
            )
            """
        )

    def query(
        self,
        *,
        subject: str = "",
        relation: str = "",
        entity: str = "",
        path: str = "",
        as_of: str = "",
        limit: int = 50,
    ) -> dict[str, list[dict[str, Any]]]:
        safe_limit = max(1, min(int(limit), 200))
        self.ensure_schema()
        with sqlite3.connect(self.path) as conn:
            conn.row_factory = sqlite3.Row
            clauses = []
            values: list[Any] = []
            if subject:
                clauses.append("lower(c.subject) = ?")
                values.append(subject.casefold())
            if relation:
                clauses.append("c.relation = ?")
                values.append(normalize_entity_key(relation).replace(" ", "_"))
            if path:
                clauses.append("c.source_path = ?")
                values.append(path)
            if entity and entity.casefold() not in {"user", "the user"}:
                clauses.append("(lower(c.subject) LIKE ? OR lower(c.value) LIKE ?)")
                entity_key = f"%{normalize_entity_key(entity)}%"
                values.extend((entity_key, entity_key))
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            claims = [
                dict(row)
                for row in conn.execute(
                    f"""
                    SELECT c.*, p.speaker, p.speaker_role, p.content_hash,
                           p.lineage_parent, p.source_uri_hash
                    FROM memory_claims c
                    JOIN claim_provenance p USING(claim_id)
                    {where}
                    ORDER BY c.observed_at DESC, c.confidence DESC
                    LIMIT ?
                    """,
                    (*values, safe_limit),
                )
            ]
            reference = as_of or date.today().isoformat()
            for claim in claims:
                claim["status"] = effective_claim_status(
                    claim["status"], claim["valid_from"], claim["valid_until"], reference)
            edge_clauses = []
            edge_values: list[Any] = []
            if entity:
                key = normalize_entity_key(entity)
                edge_clauses.append(
                    """
                    (source_entity_id IN (
                        SELECT entity_id FROM memory_entities WHERE normalized_key = ?
                     ) OR target_entity_id IN (
                        SELECT entity_id FROM memory_entities WHERE normalized_key = ?
                     ))
                    """
                )
                edge_values.extend((key, key))
            if relation:
                edge_clauses.append("relation = ?")
                edge_values.append(normalize_entity_key(relation).replace(" ", "_"))
            if path:
                edge_clauses.append("source_path = ?")
                edge_values.append(path)
            edge_where = f"WHERE {' AND '.join(edge_clauses)}" if edge_clauses else ""
            relationships = [
                dict(row)
                for row in conn.execute(
                    f"""
                    SELECT * FROM memory_edges
                    {edge_where}
                    ORDER BY confidence DESC, source_path
                    LIMIT ?
                    """,
                    (*edge_values, safe_limit),
                )
            ]
        return {"claims": claims, "relationships": relationships}

    def coverage(self) -> dict[str, Any]:
        self.ensure_schema()
        with sqlite3.connect(self.path) as conn:
            scalar = lambda table: int(
                conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            )
            trust_zones = {
                str(zone): int(count)
                for zone, count in conn.execute(
                    """
                    SELECT trust_zone, count(*)
                    FROM memory_pages GROUP BY trust_zone
                    """
                )
            }
            temporal = int(
                conn.execute(
                    """
                    SELECT count(*) FROM memory_claims
                    WHERE valid_from != '' OR valid_until != '' OR observed_at != ''
                    """
                ).fetchone()[0]
            )
        return {
            "claims": scalar("memory_claims"),
            "provenance": scalar("claim_provenance"),
            "entities": scalar("memory_entities"),
            "typed_edges": scalar("memory_edges"),
            "lifecycle_events": scalar("memory_lifecycle_events"),
            "tombstones": scalar("memory_tombstones"),
            "temporal_claims": temporal,
            "trust_zones": trust_zones,
        }

    def record_lifecycle_event(
        self,
        *,
        event_id: str,
        source_path: str,
        action: str,
        reason_hash: str,
        created_at: str,
        target_path: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.ensure_schema()
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO memory_lifecycle_events
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    source_path,
                    action,
                    reason_hash,
                    created_at,
                    target_path,
                    json.dumps(metadata or {}, sort_keys=True),
                ),
            )

    def record_tombstone(
        self,
        *,
        path_hash: str,
        content_hash: str,
        reason_hash: str,
        deleted_at: str,
        page_type: str,
        protected: bool,
    ) -> None:
        self.ensure_schema()
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO memory_tombstones
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    path_hash,
                    content_hash,
                    reason_hash,
                    deleted_at,
                    page_type,
                    int(protected),
                ),
            )

    def contradiction_candidates(
        self,
        draft_claims: list[dict[str, str]],
        *,
        current_date: str,
        limit: int = 5,
    ) -> list[dict[str, str]]:
        """Find conflicts against currently valid claim rows, not whole pages."""
        if not self.path.exists() or not draft_claims or not current_date:
            return []
        self.ensure_schema()
        return indexed_contradiction_candidates(
            self.path, draft_claims, current_date=current_date, limit=limit,
        )
