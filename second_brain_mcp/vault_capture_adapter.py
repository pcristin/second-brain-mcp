"""Bind current facade hooks to explicit capture contexts."""
from __future__ import annotations

from typing import Any
from .capture_contexts import CaptureEntryContext, MemorySaveContext, SourceIngestionContext
from .capture_entry import CaptureEntryService
from .capture_evidence import CaptureEvidenceContext, CaptureEvidenceService
from .memory_save import MemorySaveService
from .source_ingestion import SourceIngestionService
from .capture_persistence import CapturePersistenceContext
from .source_projection import SourceProjectionContext
from .memory_commit import SaveEventContext
from .memory_validation import clean_metadata_value
from .workflow_judgments import enabled as workflow_enabled
from .capture_recording import record_capture
from .vault_capture_helpers_adapter import drafting_service


def capture_entry_service(vault):
    return CaptureEntryService(CaptureEntryContext(
        preserve_source=CaptureEvidenceService(CaptureEvidenceContext(
            persistence_context(vault), vault._canonical_mutation_lock, vault._require_write,
            vault._yaml_scalar, vault._maybe_auto_reindex_embeddings)).preserve,
        require_write=vault._require_write,
        route_review=vault._route_capture_to_review,
        record_source=lambda **payload: record_capture(vault, **payload)))


def memory_save_service(vault):
    return MemorySaveService(MemorySaveContext(
        append_log=vault._append_log,
        available_path=vault._available_path,
        canonical_mutation=vault._canonical_mutation_lock,
        clean_content=vault._clean_content,
        clean_metadata=vault._clean_metadata_value,
        clean_sources=vault._clean_sources,
        clean_title=vault._clean_title,
        commit=vault._git_commit,
        persistence=persistence_context(vault),
        refresh_embeddings=vault._maybe_auto_reindex_embeddings,
        require_write=vault._require_write,
        root=vault.root,
        slugify=vault._slugify,
        update_indexes=vault._update_indexes,
        validate_enum=vault._validate_enum,
        yaml_scalar=vault._yaml_scalar,
        prepare_snapshot=None if any(getattr(vault._mutation_local, depth, 0) for depth in
                                     ('canonical_depth', 'depth', 'wiki_source_read_depth', 'wiki_source_exclusive_depth'))
                         else vault._wiki_source_read_lock,
        warm_save_catalog=lambda: _warm_save_catalog(vault)))


def _warm_save_catalog(vault):
    if vault.triage_config.enabled:
        from .project_catalog import warm_catalog
        warm_catalog(vault.root, vault._wiki_source_read_lock)


def source_ingestion_service(vault):
    return SourceIngestionService(SourceIngestionContext(
        append_entry=vault._append_review_entry,
        append_log=vault._append_log,
        available_path=vault._available_path,
        canonical_mutation=vault._canonical_mutation_lock,
        clean_sources=vault._clean_sources,
        clean_title=vault._clean_title,
        commit=vault._git_commit,
        projection=projection_context(vault),
        refresh_embeddings=vault._maybe_auto_reindex_embeddings,
        require_write=vault._require_write,
        root=vault.root,
        slugify=vault._slugify,
        validate_enum=vault._validate_enum,
        workflow_enabled=lambda: workflow_enabled(vault.verification)))


def persistence_context(vault):
    return CapturePersistenceContext(vault.root, vault._wikilink_for, vault._git_commit,
                                     SaveEventContext(vault.root, vault.triage_config))


def projection_context(vault):
    return SourceProjectionContext(vault.root, vault._slugify, vault._available_path,
                                   vault._yaml_scalar, vault._extract_facts, vault._append_index_link)


def draft_concepts_from_source(
    self,
    content: str = "",
    source_path: str | None = None,
    route: str = "draft_only",
    privacy: str = "personal",
) -> dict[str, Any]:
    return drafting_service(self).draft_concepts_from_source(content, source_path, route, privacy)


def capture_memory(
    self,
    content: str,
    intent: str = "",
    page_type: str | None = None,
    privacy: str = "personal",
    status: str | None = None,
    source_paths: list[str] | None = None,
    source_uris: list[str] | None = None,
    sources: list[str] | None = None,
    speaker: str = "user",
    speaker_role: str = "owner",
    scope: str = "global",
    observed_at: str = "",
    valid_from: str = "",
    valid_until: str = "",
    trust_zone: str = "",
    retention: str = "",
    lineage_parent: str = "",
    purpose: str = "",
) -> dict[str, Any]:
    """Capture requires explicit purpose; omission returns rejected_validation."""
    return capture_entry_service(self).capture_memory(content, intent, page_type, privacy, status, source_paths, source_uris, sources, speaker, speaker_role, scope, observed_at, valid_from, valid_until, trust_zone, retention, lineage_parent, purpose)


def save_memory(
    self,
    title: str,
    content: str,
    page_type: str = "query",
    privacy: str = "personal",
    status: str = "active",
    confidence: str = "medium",
    review_required: bool = False,
    sources: list[str] | None = None,
    speaker: str = "user",
    speaker_role: str = "owner",
    scope: str = "global",
    observed_at: str = "",
    valid_from: str = "",
    valid_until: str = "",
    trust_zone: str = "",
    retention: str = "",
    lineage_parent: str = "",
    source_uri: str = "",
    force_unique: bool = False,
    _defer_commit: bool = False,
    _preserve_unknown_observed_at: bool = False,
) -> dict[str, Any]:
    return memory_save_service(self).save_memory(title, content, page_type, privacy, status, confidence, review_required, sources, speaker, speaker_role, scope, observed_at, valid_from, valid_until, trust_zone, retention, lineage_parent, source_uri, force_unique, _defer_commit, _preserve_unknown_observed_at)


def _clean_metadata_value(
    value: Any,
    field: str,
    *,
    allow_empty: bool = False,
) -> str:
    return clean_metadata_value(value, field, allow_empty=allow_empty)


def ingest_source(
    self,
    title: str,
    content: str,
    source_path: str | None = None,
    source_uri: str | None = None,
    privacy: str = "personal",
    source_type: str = "note",
    notes: str = "",
) -> dict[str, Any]:
    return source_ingestion_service(self).ingest_source(title, content, source_path, source_uri, privacy, source_type, notes)
