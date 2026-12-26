"""Independent subject recall from indexed metadata, with eligibility before caps."""
from __future__ import annotations

from collections import deque
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Callable

from .memory_taxonomy import taxonomy_query_terms, taxonomy_score
from .recall_request import RecallRequest
from .taxonomy_filters import TaxonomyFilter
from .retrieval import query_requests_historical_context
from .temporal_selection import MAX_TEMPORAL_CHAIN_NODES, select_current
from .trust_policy import can_influence_default_recall


@dataclass(frozen=True)
class TaxonomyRecallContext:
    database_path: Path
    ensure_fresh: Callable[[], bool]
    is_fresh: Callable[[sqlite3.Connection], bool]


@dataclass(frozen=True)
class TaxonomyRecallService:
    context: TaxonomyRecallContext

    def search(self, request: RecallRequest) -> list[dict]:
        selected = TaxonomyFilter.parse(request.category, request.tags, request.tag_match)
        terms = taxonomy_query_terms(request.query)
        if not terms or not self.context.database_path.exists():
            return []
        if request.refresh_index and not self.context.ensure_fresh():
            return []
        try:
            with closing(sqlite3.connect(self.context.database_path)) as conn:
                if not self.context.is_fresh(conn):
                    return []
                placeholders = ','.join('?' for _ in terms)
                rows = conn.execute(
                    f'''SELECT DISTINCT d.metadata_json FROM taxonomy_terms t
                        JOIN taxonomy_documents d ON d.path = t.path
                        WHERE t.term IN ({placeholders})
                          AND (? = '' OR d.scope = ?)''',
                    [*sorted(terms), request.scope or '', request.scope or ''],
                ).fetchall()
                matched = {}
                for row in rows:
                    metadata = json.loads(row[0])
                    if request.project_paths is not None and metadata['path'] not in request.project_paths:
                        continue
                    if can_influence_default_recall(metadata.get('trust_zone', '')):
                        matched[metadata['path']] = metadata
                candidates = self._expand_links(conn, matched)
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
            return []

        instant = request.as_of or datetime.now(timezone.utc).isoformat()
        selection = select_current(list(candidates.values()), as_of=instant, scope=request.scope or '')
        allowed = {item['path'] for item in selection['current']}
        if request.as_of is None and query_requests_historical_context(request.query):
            allowed.update(item['path'] for item in selection['historical']
                           if item.get('temporal_state') in {'past', 'superseded'})
        ranked = [{**item, 'taxonomy_score': taxonomy_score(terms, item)}
                  for path, item in matched.items()
                  if path in allowed and selected.matches(item) and (not request.page_types or item['page_type'] in request.page_types)]
        ranked.sort(key=lambda item: (-item['taxonomy_score'], item['path']))
        return ranked[:max(request.limit * 3, 12)]

    @staticmethod
    def _expand_links(conn: sqlite3.Connection, matched: dict[str, dict]) -> dict[str, dict]:
        candidates = dict(matched)
        queue = deque((path, 0) for path in sorted(matched))
        visited = set()
        # Bound linked expansion per initial match; a large matching set must
        # not consume one shared cap before other matches can check successors.
        budget = MAX_TEMPORAL_CHAIN_NODES * max(1, len(matched))
        while queue and len(visited) < budget:
            path, depth = queue.popleft()
            if path in visited:
                continue
            visited.add(path)
            if path not in candidates:
                row = conn.execute('SELECT metadata_json FROM taxonomy_documents WHERE path = ?', (path,)).fetchone()
                if row is None:
                    continue
                metadata = json.loads(row[0])
                if not can_influence_default_recall(metadata.get('trust_zone', '')):
                    continue
                candidates[path] = metadata
            if depth >= MAX_TEMPORAL_CHAIN_NODES:
                continue
            # Discover a successor that declares only its forward supersedes
            # link as well as targets declared on the matching record itself.
            neighbors = conn.execute(
                'SELECT target_path FROM taxonomy_links WHERE source_path = ? '
                'UNION SELECT source_path FROM taxonomy_links WHERE target_path = ?',
                (path, path)).fetchall()
            queue.extend((row[0], depth + 1) for row in neighbors)
        return candidates
