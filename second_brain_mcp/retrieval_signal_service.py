"""Entity and policy-intent lookup with explicit index dependencies."""
from contextlib import closing
from .taxonomy_filters import constrain_paths
from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3
from typing import Any, Callable


@dataclass(frozen=True)
class RetrievalSignalContext:
    database_path: Path
    ensure_fresh: Callable[[], bool]
    ensure_schema: Callable[[sqlite3.Connection], None]
    is_fresh: Callable[[sqlite3.Connection], bool]
    entity_id: Callable[[str, str], str]
    extract_entities: Callable[[str], list[dict[str, str]]]
    search_terms: Callable[[str], list[str]]


class RetrievalSignalService:
    def __init__(self, context: RetrievalSignalContext):
        self.context = context

    def entity_search(
        self, query: str, limit: int = 10, *, lexical_paths: list[str] | None = None, allowed_paths=None,
    ) -> list[dict[str, Any]]:
        query_entities = self.context.extract_entities(query)
        if not query_entities:
            return []
        path = self.context.database_path
        if not path.exists():
            return []
        if not self.context.ensure_fresh():
            return []
        entity_ids = [self.context.entity_id(entity["kind"], entity["canonical_name"]) for entity in query_entities]
        placeholders = ", ".join("?" for _ in entity_ids)
        safe_limit = max(1, min(int(limit), 50))
        fetch_limit = min(max(safe_limit * 5, 50), 200)
        # Entity membership is corroborating context. Within equally strong
        # entity matches, retain the topical lexical order before the SQL cap;
        # alphabetic paths otherwise privilege old project deployment notes.
        lexical_order = {path: rank for rank, path in enumerate(dict.fromkeys(lexical_paths or []))}
        lexical_sql = "NULL"
        lexical_values = []
        if lexical_order:
            lexical_sql = "CASE documents.path " + " ".join(
                "WHEN ? THEN ?" for _ in lexical_order
            ) + f" ELSE {len(lexical_order)} END"
            lexical_values = [value for pair in lexical_order.items() for value in pair]
        try:
            with closing(sqlite3.connect(path)) as conn, conn:
                self.context.ensure_schema(conn)
                if not self.context.is_fresh(conn):
                    return []
                taxonomy_sql = constrain_paths(conn, allowed_paths)
                rows = conn.execute(
                    f"""
                    SELECT
                        documents.path,
                        documents.title,
                        documents.page_type,
                        group_concat(DISTINCT entities.canonical_name),
                        count(DISTINCT entities.entity_id) AS entity_hits
                    FROM entity_links
                    JOIN entities ON entities.entity_id = entity_links.entity_id
                    JOIN documents ON documents.path = entity_links.path
                    WHERE entities.entity_id IN ({placeholders})
                      AND documents.trust_zone IN ('protected', 'canonical', 'reviewed')
                    {taxonomy_sql}
                    GROUP BY documents.path, documents.title, documents.page_type
                    ORDER BY
                        entity_hits DESC,
                        {lexical_sql},
                        CASE documents.page_type WHEN 'decision' THEN 0 WHEN 'concept' THEN 1 ELSE 2 END,
                        documents.path
                    LIMIT ?
                    """,
                    [*entity_ids, *lexical_values, fetch_limit],
                ).fetchall()
        except sqlite3.Error:
            return []
        results = []
        for rel_path, title, page_type, entity_names, entity_hits in rows:
            names = [name for name in str(entity_names or "").split(",") if name]
            title_lower = str(title or "").lower()
            title_overlap = sum(1 for term in self.context.search_terms(query) if term in title_lower)
            results.append(
                {
                    "path": rel_path,
                    "title": title,
                    "page_type": page_type,
                    "snippet": "Matched entities: " + ", ".join(names),
                    "entity_names": names,
                    "entity_score": int(entity_hits),
                    "title_overlap": title_overlap,
                }
            )
        return sorted(
            results,
            key=lambda item: (
                -int(item.get("entity_score", 0)),
                lexical_order.get(item["path"], len(lexical_order)),
                {"decision": 0, "concept": 1}.get(str(item.get("page_type", "")), 2),
                -int(item.get("title_overlap", 0)),
                item["path"],
            ),
        )[:safe_limit]


    def type_intent_results(
        self,
        query: str,
        candidate_paths: list[str] | None = None,
        limit: int = 10,
        *, allowed_paths=None,
    ) -> list[dict[str, Any]]:
        lowered = str(query or "").lower()
        policy_intent = re.search(
            r"\b(how|why|decision|decisions|policy|protected|protection|safety|safe|confirmation|confirm|stored|storage|cache)\b",
            lowered,
        )
        if not policy_intent:
            return []
        path = self.context.database_path
        if not path.exists():
            return []
        if not self.context.ensure_fresh():
            return []
        values: list[Any] = []
        candidate_filter = ""
        sql_limit = max(1, min(int(limit), 50))
        if candidate_paths:
            unique_paths = sorted(set(candidate_paths))
            candidate_filter = " AND path IN (" + ", ".join("?" for _ in unique_paths) + ")"
            values.extend(unique_paths)
            sql_limit = max(sql_limit, len(unique_paths))
        try:
            with closing(sqlite3.connect(path)) as conn, conn:
                self.context.ensure_schema(conn)
                if not self.context.is_fresh(conn):
                    return []
                taxonomy_sql = constrain_paths(conn, allowed_paths, 'path')
                rows = conn.execute(
                    f"""
                    SELECT path, title, page_type
                    FROM documents
                    WHERE page_type = 'decision'
                      AND trust_zone IN ('protected', 'canonical', 'reviewed')
                      {candidate_filter} {taxonomy_sql}
                    ORDER BY path
                    """,
                    values,
                ).fetchall()
        except sqlite3.Error:
            return []
        if candidate_paths:
            order = {rel_path: index for index, rel_path in enumerate(candidate_paths)}
            rows = sorted(rows, key=lambda row: order.get(row[0], len(order)))
        else:
            query_terms = self.context.search_terms(query)
            rows = sorted(
                rows,
                key=lambda row: (
                    -sum(1 for term in query_terms if term in str(row[1] or "").lower()),
                    row[0],
                ),
            )
        rows = rows[:sql_limit]
        return [
            {
                "path": rel_path,
                "title": title,
                "page_type": page_type,
                "snippet": "Matched decision/policy intent.",
            }
            for rel_path, title, page_type in rows
        ]
