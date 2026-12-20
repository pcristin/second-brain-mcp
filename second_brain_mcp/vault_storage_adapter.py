"""Bind storage services to the current facade hooks; no state lives here."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from . import markdown, memory_paths, reviews
from .frontmatter import parse_frontmatter, yaml_scalar, yaml_unquote
from .retrieval import (
    chunk_fts_text, apply_lifecycle_rank, apply_status_rank, has_lifecycle_metadata,
    query_requests_historical_context, query_requests_status_context,
    lifecycle_state, parse_lifecycle_date,
)
from .memory_storage import (
    PathAccess, MetadataContext, PageMetadataService, MarkdownStorageContext,
    MarkdownStorageService, ReviewBlockStore, require_write,
)
from .memory_commit import CommitContext, GitCommitService, MemoryCommitService


def metadata_service(vault):
    return PageMetadataService(MetadataContext(
        safe_path=vault._safe_path, frontmatter=vault._frontmatter, title=vault._title,
        infer_page_type=vault._infer_page_type, parse_date_prefix=vault._parse_date_prefix))


def markdown_service(vault):
    return MarkdownStorageService(MarkdownStorageContext(
        vault.root, wikilink=vault._wikilink_for, append_index_link=vault._append_index_link))


def commit_service(vault):
    return MemoryCommitService(CommitContext(
        vault.root, vault.triage_config, vault._git_commit_without_triage))

def _append_log(self, operation: str, title: str, updated_paths: list[str]) -> str:
    return markdown_service(self).append_log(operation, title, updated_paths)

def _update_indexes(self, page_type: str, title: str, rel_path: str) -> list[str]:
    return markdown_service(self).update_indexes(page_type, title, rel_path)

def _append_index_link(self, index_path: Path, title: str, rel_path: str) -> bool:
    return markdown_service(self).append_index_link(index_path, title, rel_path)

def _wikilink_for(rel_path: str, title: str) -> str:
    return memory_paths.wikilink_for(rel_path, title)

def _git_commit(self, rel_paths: list[str], message: str) -> dict[str, Any]:
    return commit_service(self).commit(rel_paths, message)

def _git_commit_without_triage(self, rel_paths: list[str], message: str) -> dict[str, Any]:
    return GitCommitService(self.root).commit(rel_paths, message)

def _title(lines: list[str], page: Path) -> str:
    return markdown.title(lines, page)

def _frontmatter(text: str) -> dict[str, str] | None:
    return parse_frontmatter(text)

def _yaml_scalar(value: Any) -> str:
    return yaml_scalar(value)

def _yaml_unquote(value: str) -> str:
    return yaml_unquote(value)

def _page_metadata(
    self,
    rel_path: str,
    *,
    text: str | None = None,
) -> dict[str, Any]:
    return metadata_service(self).metadata(rel_path, text=text)

def _chunk_fts_text(chunk: dict[str, Any]) -> str:
    return chunk_fts_text(chunk)

def _apply_lifecycle_rank(
    self,
    score: float,
    signals: list[str],
    metadata: dict[str, Any],
    query_text: str,
) -> tuple[float, list[str]]:
    return apply_lifecycle_rank(score, signals, metadata, query_text)

def _apply_status_rank(
    self,
    score: float,
    signals: list[str],
    metadata: dict[str, Any],
    query_text: str,
) -> tuple[float, list[str]]:
    return apply_status_rank(score, signals, metadata, query_text)

def _has_lifecycle_metadata(metadata: dict[str, Any]) -> bool:
    return has_lifecycle_metadata(metadata)

def _query_requests_historical_context(query_text: str) -> bool:
    return query_requests_historical_context(query_text)

def _query_requests_status_context(query_text: str) -> str | None:
    return query_requests_status_context(query_text)

def _lifecycle_state(cls, metadata: dict[str, Any]) -> dict[str, bool]:
    return lifecycle_state(metadata)

def _parse_lifecycle_date(value: str) -> Any | None:
    return parse_lifecycle_date(value)

def _infer_page_type(rel_path: str) -> str:
    return memory_paths.infer_page_type(rel_path)

def _parse_date_prefix(name: str) -> str:
    return memory_paths.parse_date_prefix(name)

def _wikilink_targets(self, pages: list[Path]) -> dict[str, str]:
    return memory_paths.wikilink_targets(self.root, pages)

def _link_key(value: str) -> str:
    return memory_paths.link_key(value)

def _find_review_block(self, title: str, review_id: str = "") -> dict[str, Any]:
    return ReviewBlockStore(self.root, self._review_heading_title).find(title, review_id)

def _review_heading_title(heading: str) -> str:
    return reviews.review_heading_title(heading)

def _review_block_content(block: str) -> str:
    return reviews.review_block_content(block)

def _review_provenance(block: str) -> dict[str, Any]:
    return reviews.review_provenance(block)

def _read_optional(self, path: str) -> str:
    target = self._safe_path(path, must_exist=False)
    if not target.exists():
        return ""
    return target.read_text(encoding="utf-8")

def _safe_path(self, raw_path: str, must_exist: bool = True) -> Path:
    return PathAccess(self.root).safe_path(raw_path, must_exist)

def _require_write(self) -> None:
    return require_write(self.write_enabled)
