"""Legacy facade bindings for search and lifecycle services."""
import sqlite3
from pathlib import Path
from typing import Any
from .search_context import SearchContext
from .vault_search import SearchService
from .lifecycle_service import LifecycleContext, LifecycleService


def search_service(vault):
    return SearchService(SearchContext(
        root=vault.root, database_path=vault._retrieval_db_path(),
        read_snapshot=vault._wiki_source_read_lock, ensure_recovered=vault._ensure_operations_recovered,
        safe_path=vault._safe_path, search_terms=vault._search_terms, fts_query=vault._fts_query,
        frontmatter=vault._frontmatter, title=vault._title, ensure_schema=vault._ensure_retrieval_schema,
        is_fresh=vault._retrieval_index_is_fresh, memory_graph=vault._memory_graph))


def lifecycle_service(vault):
    return LifecycleService(LifecycleContext(
        root=vault.root, read_snapshot=vault._wiki_source_read_lock,
        require_write=vault._require_write, canonical_mutation=vault._canonical_mutation_lock,
        lifecycle=vault._memory_lifecycle, commit=vault._git_commit,
        rebuild_index=vault.rebuild_retrieval_index, page_metadata=vault._page_metadata,
        wikilink=vault._wikilink_for, remove_index_links=vault._remove_index_links))


# Stable facade forwarding methods.

def read_page(self, path: str) -> str:
    return self.read_page_snapshot(path)["content"]


def read_page_snapshot(self, path: str, *, include_spans: bool = False,
                       expected_content_sha256: str = '') -> dict[str, Any]:
    return self.search.read_page_snapshot(path, include_spans=include_spans,
                                          expected_content_sha256=expected_content_sha256)


def _searchable_markdown_pages(self) -> list[Path]:
    return self.search._searchable_markdown_pages()


def _source_markdown_pages(self) -> list[Path]:
    return self.search._source_markdown_pages()


def search_wiki(self, query: str, *, category=None, tags=None, tag_match='and', project=None) -> list[dict[str, Any]]:
    if project is not None:
        from .taxonomy_filters import TaxonomyFilter
        from .project_catalog import resolve_recall_project
        selected = TaxonomyFilter.parse(category, tags, tag_match)
        with self._wiki_source_read_lock():
            _, paths = resolve_recall_project(self.root, project)
            eligible = self.search.eligible_recall_paths(selected)
            return self.search.search_eligible_wiki(query, sorted(paths & eligible))
    return self.search.search_wiki(
        query, category=category, tags=tags, tag_match=tag_match, fts_search=self._search_wiki_fts,
        pages=self._searchable_markdown_pages, markdown_search=self._search_markdown_pages)


def search_sources(self, query: str, *, category=None, tags=None, tag_match='and') -> list[dict[str, Any]]:
    return self.search.search_sources(
        query, category=category, tags=tags, tag_match=tag_match, pages=self._source_markdown_pages, markdown_search=self._search_markdown_pages)


def _search_markdown_pages(
    self,
    terms: list[str],
    pages: list[Path],
) -> list[dict[str, Any]]:
    return self.search._search_markdown_pages(terms, pages)


def query_memory_graph(
    self,
    query: str = "",
    entity: str = "",
    relation: str = "",
    path: str = "",
    as_of: str = "",
    limit: int = 50,
) -> dict[str, Any]:
    return self.search.query_memory_graph(query, entity, relation, path, as_of, limit)


def _search_wiki_fts(self, query: str, limit: int = 50) -> list[dict[str, Any]] | None:
    return self.search._search_wiki_fts(query, limit, snippet=self._expanded_chunk_snippet)


def _expanded_chunk_snippet(conn: sqlite3.Connection, rel_path: str, ordinal: int) -> str:
    from .vault_search import SearchService
    return SearchService._expanded_chunk_snippet(conn, rel_path, ordinal)


def list_recent(self, limit: int = 10, *, allowed_paths=None, project=None) -> list[dict[str, Any]]:
    with self._wiki_source_read_lock():
        if project is not None:
            from .project_catalog import resolve_recall_project
            _, paths = resolve_recall_project(self.root, project)
            allowed_paths = paths if allowed_paths is None else paths.intersection(allowed_paths)
        return self.search._list_recent_snapshot(limit, allowed_paths=allowed_paths) if allowed_paths is not None else self._list_recent_snapshot(limit)


def _list_recent_snapshot(self, limit: int) -> list[dict[str, Any]]:
    return self.search._list_recent_snapshot(limit)
