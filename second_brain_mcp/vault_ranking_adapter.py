"""Compatibility bindings for scalar ranking, index forwarding and SQL signals."""
import sqlite3
from typing import Any
from . import markdown
from .frontmatter import strip_frontmatter
from .retrieval import (embedding_cache_key, cosine_similarity, vector_norm,
    reciprocal_rank_fusion, search_terms, query_requests_meta_context,
    is_meta_context_page, fts_query, combined_ranked_results)
from .retrieval_signals import entity_id, extract_entities, strong_entity_results
from .retrieval_signal_service import RetrievalSignalContext, RetrievalSignalService


def signal_service(vault):
    return RetrievalSignalService(RetrievalSignalContext(
        database_path=vault._retrieval_db_path(), ensure_fresh=vault._ensure_fresh_retrieval_index,
        ensure_schema=vault._ensure_retrieval_schema, is_fresh=vault._retrieval_index_is_fresh,
        entity_id=vault._entity_id, extract_entities=vault._extract_entities,
        search_terms=vault._search_terms))


def _embedding_cache_key(path: str, content_hash: str, model: str, dimensions: int) -> str:
    return embedding_cache_key(path, content_hash, model, dimensions)


def _cosine_similarity(
    left: list[float],
    right: list[float],
    *,
    left_norm: float | None = None,
) -> float:
    return cosine_similarity(left, right, left_norm=left_norm)


def _embedding_norm(values: list[float]) -> float:
    return vector_norm(values)


def _reciprocal_rank_fusion(
    ranked_sources: list[tuple[str, list[dict[str, Any]], float]],
    key: str = "path",
    rank_constant: int = 60,
) -> dict[str, dict[str, Any]]:
    return reciprocal_rank_fusion(ranked_sources, key=key, rank_constant=rank_constant)


def _search_terms(query: str) -> list[str]:
    return search_terms(query)


def _query_requests_meta_context(cls, query: str) -> bool:
    return query_requests_meta_context(query)


def _is_meta_context_page(metadata: dict[str, Any]) -> bool:
    return is_meta_context_page(metadata)


def _fts_query(cls, query: str) -> str:
    return fts_query(query)


def _wiki_page_hashes(
    self,
    previous_hashes: dict[str, str] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    return self.index_management.page_hashes(previous_hashes)


def _wiki_fingerprint(
    self,
    page_hashes: dict[str, str] | None = None,
) -> str:
    return self.index_management.fingerprint(page_hashes)


def _retrieval_index_is_fresh(self, conn: sqlite3.Connection) -> bool:
    return self.index_management.is_fresh(conn, locked_check=self._retrieval_index_is_fresh_locked)


def _retrieval_index_is_fresh_locked(self, conn: sqlite3.Connection) -> bool:
    return self.index_management.is_fresh_locked(conn)


def _ensure_fresh_retrieval_index(self) -> bool:
    return self.index_management.ensure_fresh()


def _combined_ranked_results(
    items: list[dict[str, Any]],
    fusion: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    return combined_ranked_results(items, fusion)


def _entity_id(kind: str, canonical_name: str) -> str:
    return entity_id(kind, canonical_name)


def _extract_entities(text: str) -> list[dict[str, str]]:
    return extract_entities(text)


def _entity_search(
    self, query: str, limit: int = 10, *, lexical_paths: list[str] | None = None, allowed_paths=None,
) -> list[dict[str, Any]]:
    return signal_service(self).entity_search(query, limit, lexical_paths=lexical_paths, **({"allowed_paths": allowed_paths} if allowed_paths is not None else {}))


def _strong_entity_results(entity_results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return strong_entity_results(entity_results)


def _type_intent_results(
    self,
    query: str,
    candidate_paths: list[str] | None = None,
    limit: int = 10,
    *, allowed_paths=None,
) -> list[dict[str, Any]]:
    return signal_service(self).type_intent_results(query, candidate_paths, limit, **({"allowed_paths": allowed_paths} if allowed_paths is not None else {}))


def _strip_frontmatter(text: str) -> str:
    return strip_frontmatter(text)


def _first_snippet(text: str) -> str:
    return markdown.first_snippet(text)
