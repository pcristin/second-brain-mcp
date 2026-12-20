"""Explicit dependencies for capture services; no Vault object or attribute proxy."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, ContextManager
from .capture_persistence import CapturePersistenceContext
from .source_projection import SourceProjectionContext


@dataclass(frozen=True)
class CaptureEntryContext:
    preserve_source: Callable[..., dict[str, Any]]
    require_write: Callable[[], None]
    route_review: Callable[..., dict[str, Any]]
    record_source: Callable[..., dict[str, Any]]


@dataclass(frozen=True)
class MemorySaveContext:
    append_log: Callable[[str, str, list[str]], str]
    available_path: Callable[[Path], Path]
    canonical_mutation: Callable[[], ContextManager]
    clean_content: Callable[[str], str]
    clean_metadata: Callable[..., str]
    clean_sources: Callable[[list[str]], list[str]]
    clean_title: Callable[[str], str]
    commit: Callable[[list[str], str], dict[str, Any]]
    persistence: CapturePersistenceContext
    refresh_embeddings: Callable[[], dict[str, Any]]
    require_write: Callable[[], None]
    root: Path
    slugify: Callable[[str], str]
    update_indexes: Callable[[str, str, str], list[str]]
    validate_enum: Callable[..., str]
    yaml_scalar: Callable[[Any], str]
    warm_save_catalog: Callable[[], None] | None = None
    prepare_snapshot: Callable[[], ContextManager] | None = None


@dataclass(frozen=True)
class MemoryAppendContext:
    append_log: Callable[[str, str, list[str]], str]
    commit: Callable[[list[str], str], dict[str, Any]]
    refresh_embeddings: Callable[[], dict[str, Any]]
    safe_path: Callable[..., Path]
    slugify: Callable[[str], str]


@dataclass(frozen=True)
class SourceIngestionContext:
    append_entry: Callable[[str, str, str], dict[str, str]]
    append_log: Callable[[str, str, list[str]], str]
    available_path: Callable[[Path], Path]
    canonical_mutation: Callable[[], ContextManager]
    clean_sources: Callable[[list[str]], list[str]]
    clean_title: Callable[[str], str]
    commit: Callable[[list[str], str], dict[str, Any]]
    projection: SourceProjectionContext
    refresh_embeddings: Callable[[], dict[str, Any]]
    require_write: Callable[[], None]
    root: Path
    slugify: Callable[[str], str]
    validate_enum: Callable[..., str]
    workflow_enabled: Callable[[], bool]


@dataclass(frozen=True)
class CaptureDraftContext:
    append_review: Callable[..., dict[str, Any]]
    clean_content: Callable[[str], str]
    clean_title: Callable[[str], str]
    client: Callable[[], Any]
    extract_facts: Callable[[str], list[str]]
    normalize_confidence: Callable[[Any], str]
    normalize_status: Callable[[Any], str]
    require_provider: Callable[[], None]
    require_write: Callable[[], None]
    route_concept_drafts: Callable[[dict[str, Any], str, str, str | None], list[dict[str, Any]]]
    safe_path: Callable[..., Path]
    save_memory: Callable[..., dict[str, Any]]
    validate_enum: Callable[..., str]


@dataclass(frozen=True)
class CaptureCandidateContext:
    is_active: Callable[[dict[str, Any]], bool]
    page_metadata: Callable[..., dict[str, Any]]
    search_wiki: Callable[[str], list[dict[str, Any]]]
    stored_conflicts: Callable[..., list[dict[str, str]]]
    wiki_embedding_pages: Callable[[], list[dict[str, Any]]]


@dataclass(frozen=True)
class CaptureRoutingContext:
    append_review: Callable[..., dict[str, Any]]
    capture_review_content: Callable[..., str]
