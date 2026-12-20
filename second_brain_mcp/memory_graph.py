"""Derived claim/entity graph rebuild, query, and recall signals."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

from .claim_extraction import extract_page_intelligence
from .claim_store import ClaimStore
from .entity_resolution import normalize_entity_key
from .graph_recall_corpus import graph_rows
from .frontmatter import parse_frontmatter
from .trust_policy import can_influence_default_recall, trust_zone_for_path


TOKEN_RE = re.compile(r"[A-Za-z0-9_]{2,}")
GRAPH_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "did",
    "do",
    "does",
    "for",
    "how",
    "in",
    "is",
    "it",
    "of",
    "on",
    "the",
    "to",
    "was",
    "what",
    "when",
    "where",
    "which",
    "who",
    "why",
}


class MemoryGraph:
    def __init__(self, root: Path, database: Path) -> None:
        self.root = Path(root)
        self.database = Path(database)
        self.store = ClaimStore(self.database)

    def rebuild(self) -> dict[str, Any]:
        paths: set[str] = set()
        wiki = self.root / "wiki"
        if wiki.exists():
            for page in sorted(wiki.rglob("*.md")):
                relative = page.relative_to(self.root).as_posix()
                text = page.read_text(encoding="utf-8", errors="replace")
                metadata = parse_frontmatter(text) or {}
                if not can_influence_default_recall(
                    trust_zone_for_path(relative, metadata)
                ):
                    continue
                paths.add(relative)
                self.store.replace_page(
                    extract_page_intelligence(relative, text)
                )
        self.store.prune_pages(paths)
        return {"pages": len(paths), **self.store.coverage()}

    def query(
        self,
        *,
        query: str = "",
        entity: str = "",
        relation: str = "",
        path: str = "",
        as_of: str = "",
        limit: int = 50,
    ) -> dict[str, Any]:
        if not entity and query:
            entity = query
        result = self.store.query(
            subject=entity if entity.casefold() in {"user", "the user"} else "",
            relation=relation,
            entity=entity,
            path=path,
            as_of=as_of,
            limit=limit,
        )
        result["coverage"] = self.store.coverage()
        return result

    def recall_results(
        self,
        query: str,
        *,
        limit: int = 10,
        allowed_paths=None,
    ) -> list[dict[str, Any]]:
        terms = {
            normalize_entity_key(token)
            for token in TOKEN_RE.findall(str(query))
            if (
                normalize_entity_key(token)
                and normalize_entity_key(token) not in GRAPH_STOPWORDS
                and not normalize_entity_key(token).isdigit()
            )
        }
        if not terms or not self.database.exists():
            return []
        scores: dict[str, float] = {}
        titles: dict[str, str] = {}
        with sqlite3.connect(self.database) as conn:
            self.store.ensure_schema_on(conn)
            corpus = graph_rows(conn, self.database) if any("_" not in term for term in terms) else None
            for term in terms:
                if corpus is not None and "_" not in term:
                    rows = corpus.matches(term)
                else:
                    rows = conn.execute(
                        """
                        SELECT matched.source_path, p.title, matched.confidence
                        FROM (
                            SELECT DISTINCT source_path, confidence
                            FROM memory_edges
                            WHERE source_name LIKE ? OR target_name LIKE ? OR relation LIKE ?
                        ) AS matched
                        JOIN memory_pages p ON p.source_path = matched.source_path
                        WHERE p.trust_zone IN ('protected', 'canonical', 'reviewed')
                        """,
                        (f"%{term}%",) * 3,
                    )
                for path, title, confidence in rows:
                    scores[str(path)] = scores.get(str(path), 0.0) + float(confidence)
                    titles[str(path)] = str(title)
        if allowed_paths is not None:
            allowed = set(allowed_paths)
            scores = {path: score for path, score in scores.items() if path in allowed}
        ranked = sorted(scores, key=lambda path: (-scores[path], path))
        return [
            {
                "path": path,
                "title": titles.get(path, ""),
                "score": scores[path],
                "rank_signals": ["graph"],
                "reason": "matched by typed memory graph",
            }
            for path in ranked[: max(1, min(int(limit), 50))]
        ]
