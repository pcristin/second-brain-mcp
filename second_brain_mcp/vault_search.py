"""Guarded local search independent of Vault inheritance."""
from __future__ import annotations
from contextlib import closing
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import sqlite3
from typing import Any
from .search_context import SearchContext
from .fts_documents import best_documents
from .memory_paths import infer_page_type
from .triage_evidence import safe_evidence_path
from .taxonomy_filters import TaxonomyFilter
from .trust_policy import can_influence_default_recall, trust_zone_for_path


def _recent_page_times(wiki: Path, allowed_paths):
    # Match Path.rglob's ordering for tied mtimes. It yields a directory's
    # children before their descendants, and never descends a symlink.
    groups = [[(wiki, 'wiki/')]]
    while groups:
        descendant_groups = []
        for directory, prefix in groups.pop():
            children = []
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                children.append((entry.path, prefix + entry.name + '/'))
                            if not entry.name.endswith('.md'):
                                continue
                            rel = prefix + entry.name
                            if allowed_paths is None or rel in allowed_paths:
                                yield entry.stat().st_mtime, rel
                        except OSError:
                            continue
            except OSError:
                continue
            if children:
                descendant_groups.append(children)
        groups.extend(reversed(descendant_groups))


@dataclass(frozen=True)
class SearchService:
    context: SearchContext

    def read_page(self, path: str) -> str:
        return self.read_page_snapshot(path)["content"]

    def read_page_snapshot(self, path: str, *, include_spans: bool = False,
                           expected_content_sha256: str = '') -> dict[str, Any]:
        """Return text and exact stored-byte identity from one guarded read."""
        from .page_evidence import spans_for, validate_options
        validate_options(include_spans, expected_content_sha256)
        with self.context.read_snapshot():
            target = self.context.safe_path(path)
            if target.suffix != ".md":
                raise ValueError("only Markdown pages are exposed")
            raw = target.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if expected_content_sha256 and expected_content_sha256 != digest:
                raise ValueError('source_changed')
            content = raw.decode("utf-8")
            # Match Path.read_text's universal-newline string API while retaining
            # the digest of the exact bytes read under this same source snapshot.
            content = content.replace("\r\n", "\n").replace("\r", "\n")
            result = {
                "content": content,
                "content_sha256": digest,
            }
            if include_spans:
                result['spans'] = spans_for(
                    target.relative_to(self.context.root).as_posix(), content, digest)
            return result

    def _searchable_markdown_pages(self) -> list[Path]:
        root = self.context.root / "wiki"
        if not root.exists():
            return []
        pages = []
        for page in sorted(root.rglob("*.md")):
            rel = page.relative_to(self.context.root).as_posix()
            metadata = self.context.frontmatter(
                page.read_text(encoding="utf-8", errors="replace")
            ) or {}
            if can_influence_default_recall(trust_zone_for_path(rel, metadata)):
                pages.append(page)
        return pages

    def _source_markdown_pages(self) -> list[Path]:
        root = self.context.root / "raw" / "sources"
        return sorted(root.rglob("*.md")) if root.exists() else []

    def search_wiki(self, query: str, *, fts_search=None, pages=None, markdown_search=None, category=None, tags=None, tag_match='and') -> list[dict[str, Any]]:
        selected = TaxonomyFilter.parse(category, tags, tag_match)
        with self.context.read_snapshot():
            if selected.active:
                eligible = [p for p in (pages or self._searchable_markdown_pages)()
                            if selected.page_matches(self.context.root, p.relative_to(self.context.root).as_posix())]
                results = self._search_wiki_fts(query, allowed_paths=[p.relative_to(self.context.root).as_posix() for p in eligible])
                return results if results is not None else self._search_markdown_pages(self.context.search_terms(query), eligible)
            terms = self.context.search_terms(query)
            if not terms:
                return []

            fts_results = (fts_search or self._search_wiki_fts)(query)
            if fts_results is not None:
                return fts_results

            return (markdown_search or self._search_markdown_pages)(
                terms, (pages or self._searchable_markdown_pages)())

    def search_scoped_wiki(self, query: str, scope: str, *, category=None, tags=None, tag_match='and') -> list[dict[str, Any]]:
        """Apply exact metadata scope before either backend's candidate limit.

        Scope is not inferred from titles or project mentions. Read eligibility
        under the caller's snapshot rather than trusting a stale derived field.
        """
        selected = TaxonomyFilter.parse(category, tags, tag_match)
        with self.context.read_snapshot():
            paths = self.eligible_recall_paths(selected, scope=scope)
            return self.search_eligible_wiki(query, paths)

    def eligible_recall_paths(self, selected: TaxonomyFilter, *, scope=None, page_types=()) -> set[str]:
        """Select live canonical documents before limiting any local signal."""
        from .vault_refresh import active_recall_refresh
        with self.context.read_snapshot() as generation:
            memo = active_recall_refresh(self.context.root)
            texts = (memo.page_texts if memo is not None and memo.result
                     and memo.source_generation == generation else None)
            paths = texts if texts is not None else (
                page.relative_to(self.context.root).as_posix()
                for page in (self.context.root/'wiki').rglob('*.md'))
            eligible = set()
            for rel in paths:
                try:
                    text = (texts[rel] if texts is not None else
                            safe_evidence_path(self.context.root, rel).read_text(encoding='utf-8'))
                    metadata = self.context.frontmatter(text) or {}
                    if (not can_influence_default_recall(trust_zone_for_path(rel, metadata))
                            or metadata.get('retracted_at')
                            or (scope and str(metadata.get('scope') or 'global') != scope)
                            or (page_types and (metadata.get('type') or infer_page_type(rel)) not in page_types)
                            or (selected.active and not selected.matches(metadata))):
                        continue
                    if texts is not None:
                        safe_evidence_path(self.context.root, rel)
                    eligible.add(rel)
                except (OSError, ValueError, UnicodeError):
                    continue
            return eligible

    def search_eligible_wiki(self, query, paths):
        if not paths:
            return []
        results = self._search_wiki_fts(query, allowed_paths=paths)
        if results is not None:
            return results
        return self._search_markdown_pages(self.context.search_terms(query),
                                           [self.context.root / rel for rel in paths])

    def search_sources(self, query: str, *, pages=None, markdown_search=None, category=None, tags=None, tag_match='and') -> list[dict[str, Any]]:
        """Explicitly search untrusted source material outside normal recall."""
        with self.context.read_snapshot():
            selected = TaxonomyFilter.parse(category, tags, tag_match)
            self.context.ensure_recovered()
            terms = self.context.search_terms(query)
            if not terms:
                return []
            return (markdown_search or self._search_markdown_pages)(
                terms, [p for p in (pages or self._source_markdown_pages)()
                        if not selected.active or selected.page_matches(self.context.root, p.relative_to(self.context.root).as_posix())])


    def _search_markdown_pages(
        self,
        terms: list[str],
        pages: list[Path],
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for page in pages:
            rel = page.relative_to(self.context.root).as_posix()
            lines = page.read_text(encoding="utf-8", errors="replace").splitlines()
            title = self.context.title(lines, page)
            score = 0
            snippets = []
            haystack_title = title.lower()
            haystack_path = rel.lower()
            for term in terms:
                if term in haystack_title:
                    score += 10
                if term in haystack_path:
                    score += 3
            best_line_hits = 0
            for line_no, line in enumerate(lines, 1):
                lower = line.lower()
                line_hits = sum(1 for term in terms if term in lower)
                if line_hits:
                    best_line_hits = max(best_line_hits, line_hits)
                    snippets.append({"line": line_no, "text": line.strip()})
            score += best_line_hits
            if score:
                results.append(
                    {
                        "path": rel,
                        "title": title,
                        "score": score,
                        "snippets": snippets[:5],
                        "matches": [snippet["text"] for snippet in snippets[:5]],
                    }
                )
        return sorted(results, key=lambda item: (-item["score"], item["path"]))[:50]

    def query_memory_graph(
        self,
        query: str = "",
        entity: str = "",
        relation: str = "",
        path: str = "",
        as_of: str = "",
        limit: int = 50,
    ) -> dict[str, Any]:
        with self.context.read_snapshot():
            return self.context.memory_graph().query(
                query=query,
                entity=entity,
                relation=relation,
                path=path,
                as_of=as_of,
                limit=limit,
            )

    def _search_wiki_fts(self, query: str, limit: int = 50, *, snippet=None, allowed_paths=None) -> list[dict[str, Any]] | None:
        path = self.context.database_path
        if not path.exists():
            return None
        fts_query = self.context.fts_query(query)
        if not fts_query:
            return []
        try:
            with closing(sqlite3.connect(path)) as conn, conn:
                self.context.ensure_schema(conn)
                conn.commit()  # Finish any legacy schema migration before taking a read snapshot.
                conn.execute('BEGIN')
                if not self.context.is_fresh(conn):
                    return None
                scope_filter = ''
                if allowed_paths is not None:
                    conn.execute('CREATE TEMP TABLE recall_scope_paths (path TEXT PRIMARY KEY)')
                    conn.executemany('INSERT INTO recall_scope_paths VALUES (?)',
                                     ((path,) for path in allowed_paths))
                    scope_filter = 'AND documents.path IN (SELECT path FROM recall_scope_paths)'
                rows = best_documents(conn, fts_query, scope_filter, max(1, min(int(limit), 50)))
                grouped: dict[str, dict[str, Any]] = {}
                for rel_path, title, ordinal, rank in rows:
                    score = -float(rank) if float(rank) < 0 else 1.0 / (1.0 + float(rank))
                    snippet_text = (snippet or self._expanded_chunk_snippet)(conn, rel_path, int(ordinal))
                    existing = grouped.get(rel_path)
                    if existing is None:
                        grouped[rel_path] = {
                            "path": rel_path,
                            "title": title,
                            "score": score,
                            "snippets": [{"line": 0, "text": snippet_text}],
                            "matches": [snippet_text],
                        }
                        continue
                    existing["score"] = max(existing["score"], score)
                    if len(existing["snippets"]) < 5:
                        existing["snippets"].append({"line": 0, "text": snippet_text})
                        existing["matches"].append(snippet_text)
        except sqlite3.Error:
            return None
        return sorted(grouped.values(), key=lambda item: (-item["score"], item["path"]))[: max(1, min(int(limit), 50))]

    @staticmethod
    def _expanded_chunk_snippet(conn: sqlite3.Connection, rel_path: str, ordinal: int) -> str:
        rows = conn.execute(
            """
            SELECT heading, text
            FROM chunks
            WHERE path = ?
              AND ordinal BETWEEN ? AND ?
            ORDER BY ordinal
            """,
            (rel_path, max(0, ordinal - 1), ordinal + 1),
        ).fetchall()
        snippet_parts = []
        for heading, text in rows:
            snippet = f"{heading}\n{text}".strip()
            if snippet:
                snippet_parts.append(snippet)
        return "\n\n".join(snippet_parts)

    def list_recent(self, limit: int = 10, *, allowed_paths=None) -> list[dict[str, Any]]:
        with self.context.read_snapshot():
            return self._list_recent_snapshot(limit, allowed_paths=allowed_paths)

    def _list_recent_snapshot(self, limit: int, *, allowed_paths=None) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 100))
        wiki = self.context.root / "wiki"
        from .vault_refresh import ScannedPageTexts, active_recall_refresh
        memo = active_recall_refresh(self.context.root)
        pages = None
        if memo is not None and memo.result and isinstance(memo.page_texts, ScannedPageTexts):
            with self.context.read_snapshot() as generation:
                if memo.source_generation == generation:
                    pages = memo.page_texts.recent_pages
                    if allowed_paths is not None:
                        pages = ((mtime, rel) for mtime, rel in pages if rel in allowed_paths)
        if pages is None:
            pages = sorted(_recent_page_times(wiki, allowed_paths), key=lambda item: item[0], reverse=True)

        recent = []
        for mtime, rel in pages:
            page = self.context.root / rel
            try:
                text = page.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            metadata = self.context.frontmatter(text) or {}
            if not can_influence_default_recall(
                trust_zone_for_path(rel, metadata)
            ):
                continue
            recent.append(
                {
                    "path": rel,
                    "mtime": mtime,
                    "title": self.context.title(
                        text.splitlines(),
                        page,
                    ),
                }
            )
            if len(recent) >= safe_limit:
                break
        return recent
