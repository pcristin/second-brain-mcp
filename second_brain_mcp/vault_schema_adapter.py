"""Legacy schema/chunk/page bindings confined to the Vault facade."""
from typing import Any
import sqlite3
from .audit import write_audit_record, audit_paths
from .retrieval_schema import RetrievalSchema
from .chunking_service import ChunkingContext, ChunkingService
from .retrieval_pages import RetrievalPageContext, RetrievalPageService


def chunking_service(cls):
    return ChunkingService(ChunkingContext(
        split_text=cls._split_retrieval_chunk_text, clean_text=cls._clean_retrieval_chunk_text,
        build_chunk=cls._build_retrieval_chunk, within_bounds=cls._retrieval_chunk_within_bounds,
        estimate_tokens=cls._estimated_embedding_token_count,
        split_long_paragraph=cls._split_long_retrieval_paragraph))


def page_service(vault):
    return RetrievalPageService(RetrievalPageContext(
        root=vault.root, frontmatter=vault._frontmatter, title=vault._title,
        strip_frontmatter=vault._strip_frontmatter, first_snippet=vault._first_snippet,
        infer_page_type=vault._infer_page_type, wiki_pages=vault._wiki_embedding_pages,
        retrieval_pages=vault._retrieval_embedding_pages, append_chunks=vault._append_retrieval_chunks))

def _ensure_retrieval_schema(conn: sqlite3.Connection) -> None:
    return RetrievalSchema.ensure(conn)

def _ensure_chunk_embedding_schema(conn: sqlite3.Connection) -> None:
    return RetrievalSchema.ensure_chunk_embeddings(conn)

def _create_chunk_embedding_schema(conn: sqlite3.Connection) -> None:
    return RetrievalSchema.create_chunk_embeddings(conn)

def audit_tool_call(self, tool: str, arguments: dict[str, Any], ok: bool, duration_ms: int, result: Any | None=None, error: str | None=None) -> None:
    write_audit_record(self.root, tool, arguments, ok, duration_ms, result=result, error=error)

def _audit_paths(value: Any) -> list[str]:
    return audit_paths(value)

def _wiki_embedding_pages(self) -> list[dict[str, Any]]:
    return page_service(self).wiki_pages()

def _raw_source_embedding_pages(self) -> list[dict[str, Any]]:
    return page_service(self).raw_source_pages()

def _retrieval_embedding_pages(self) -> list[dict[str, Any]]:
    return page_service(self).retrieval_pages()

def _wiki_retrieval_chunks(self) -> list[dict[str, Any]]:
    return page_service(self).chunks()

def _append_retrieval_chunks(cls, chunks: list[dict[str, Any]], page: dict[str, Any], ordinal: int, heading: str, text: str, identity_counts: dict[tuple[str, str], int]) -> int:
    return chunking_service(cls).append(chunks, page, ordinal, heading, text, identity_counts)

def _split_retrieval_chunk_text(cls, text: str) -> list[str]:
    return chunking_service(cls).split_text(text)

def _retrieval_chunk_within_bounds(cls, text: str) -> bool:
    return chunking_service(cls).within_bounds(text)

def _estimated_embedding_token_count(text: str) -> int:
    return ChunkingService.estimate_tokens(text)

def _split_long_retrieval_paragraph(cls, paragraph: str) -> list[str]:
    return chunking_service(cls).split_long_paragraph(paragraph)

def _clean_retrieval_chunk_text(text: str) -> str:
    return ChunkingService.clean_text(text)

def _build_retrieval_chunk(page: dict[str, Any], ordinal: int, heading: str, text: str, identity_ordinal: int=0) -> dict[str, Any]:
    return ChunkingService.build_chunk(page, ordinal, heading, text, identity_ordinal)
