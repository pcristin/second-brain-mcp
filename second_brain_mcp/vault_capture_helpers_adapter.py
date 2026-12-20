"""Bind current facade hooks to explicit capture_helpers contexts."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from .capture_contexts import CaptureDraftContext, CaptureCandidateContext, CaptureRoutingContext, MemoryAppendContext
from .capture_drafting import CaptureDraftService
from .capture_candidates import CaptureCandidateService, is_active_canonical_page
from .capture_routing import CaptureRoutingService
from .memory_save import MemoryAppendService
from . import markdown, memory_paths, memory_validation
from .memory_capture import (
    memory_body, capture_routing_reasons, capture_review_content, extract_simple_claims,
    normalize_claim_relation, normalize_claim_part, claim_values_conflict,
)


def memory_append_service(vault):
    return MemoryAppendService(MemoryAppendContext(
        append_log=vault._append_log,
        commit=vault._git_commit,
        refresh_embeddings=vault._maybe_auto_reindex_embeddings,
        safe_path=vault._safe_path,
        slugify=vault._slugify))


def drafting_service(vault):
    return CaptureDraftService(CaptureDraftContext(
        append_review=vault.append_review,
        clean_content=vault._clean_content,
        clean_title=vault._clean_title,
        client=vault._openai,
        extract_facts=vault._extract_facts,
        normalize_confidence=vault._normalize_confidence,
        normalize_status=vault._normalize_status,
        require_provider=vault._require_openai,
        require_write=vault._require_write,
        route_concept_drafts=vault._route_concept_drafts,
        safe_path=vault._safe_path,
        save_memory=vault.save_memory,
        validate_enum=vault._validate_enum))


def capture_candidates_service(vault):
    return CaptureCandidateService(CaptureCandidateContext(
        is_active=vault._is_active_canonical_page,
        page_metadata=vault._page_metadata,
        search_wiki=vault.search_wiki,
        stored_conflicts=lambda claims, **kwargs: vault._memory_graph().store.contradiction_candidates(claims, **kwargs),
        wiki_embedding_pages=vault._wiki_embedding_pages))


def capture_routing_service(vault):
    return CaptureRoutingService(CaptureRoutingContext(
        append_review=vault.append_review,
        capture_review_content=vault._capture_review_content))


def _draft_memory_with_retry(self, content: str, intent: str) -> dict[str, Any]:
    return drafting_service(self).draft_memory_with_retry(content, intent)


def _normalize_memory_draft(
    self,
    draft: dict[str, Any],
    page_type: str | None,
    status: str | None,
) -> dict[str, Any]:
    return drafting_service(self).normalize_memory_draft(draft, page_type, status)


def _memory_body(draft: dict[str, Any]) -> str:
    return memory_body(draft)


def _capture_routing_reasons(
    self,
    draft: dict[str, Any],
    contradiction_candidates: list[dict[str, str]],
) -> list[str]:
    return capture_routing_reasons(draft, contradiction_candidates)


def _route_capture_to_review(
    self,
    *,
    title: str,
    body: str,
    page_type: str,
    status: str,
    privacy: str,
    confidence: str,
    decision_reason: str,
    warnings: list[str],
    routing_reasons: list[str],
    duplicate_candidates: list[dict[str, str]],
    contradiction_candidates: list[dict[str, str]],
    source_list: list[str],
    provenance: dict[str, Any],
) -> dict[str, Any]:
    return capture_routing_service(self).route_capture_to_review(title=title, body=body, page_type=page_type, status=status, privacy=privacy, confidence=confidence, decision_reason=decision_reason, warnings=warnings, routing_reasons=routing_reasons, duplicate_candidates=duplicate_candidates, contradiction_candidates=contradiction_candidates, source_list=source_list, provenance=provenance)


def _capture_review_content(
    *,
    body: str,
    page_type: str,
    status: str,
    confidence: str,
    decision_reason: str,
    warnings: list[str],
    routing_reasons: list[str],
    duplicate_candidates: list[dict[str, str]],
    contradiction_candidates: list[dict[str, str]],
    source_list: list[str],
    provenance: dict[str, Any] | None = None,
) -> str:
    return capture_review_content(
        body=body,
        page_type=page_type,
        status=status,
        confidence=confidence,
        decision_reason=decision_reason,
        warnings=warnings,
        routing_reasons=routing_reasons,
        duplicate_candidates=duplicate_candidates,
        contradiction_candidates=contradiction_candidates,
        source_list=source_list,
        provenance=provenance,
    )


def _contradiction_candidates(self, draft: dict[str, Any]) -> list[dict[str, str]]:
    return capture_candidates_service(self).contradiction_candidates(draft)


def _is_active_canonical_page(page: dict[str, Any]) -> bool:
    return is_active_canonical_page(page)


def _claims_from_text(text: str) -> list[dict[str, str]]:
    return extract_simple_claims(text)


def _normalize_claim_relation(value: str) -> str:
    return normalize_claim_relation(value)


def _normalize_claim_part(value: str) -> str:
    return normalize_claim_part(value)


def _claim_values_conflict(draft_value: str, canonical_value: str) -> bool:
    return claim_values_conflict(draft_value, canonical_value)


def _normalize_status(self, value: Any) -> str:
    return memory_validation.normalize_status(value)


def _normalize_confidence(self, value: Any) -> str:
    return memory_validation.normalize_confidence(value)


def _append_memory_update(
    self,
    rel_path: str,
    title: str,
    content: str,
    confidence: str,
    review_required: bool,
) -> dict[str, Any]:
    return memory_append_service(self).append_memory_update(rel_path, title, content, confidence, review_required)


def _duplicate_candidates(self, title: str, body: str, page_type: str) -> list[dict[str, str]]:
    return capture_candidates_service(self).duplicate_candidates(title, body, page_type)


def _route_concept_drafts(
    self,
    drafted: dict[str, Any],
    route: str,
    privacy: str,
    source_path: str | None,
) -> list[dict[str, Any]]:
    return drafting_service(self).route_concept_drafts(drafted, route, privacy, source_path)


def _extract_facts(content: str) -> list[str]:
    return markdown.extract_facts(content)


def _clean_title(title: str) -> str:
    return memory_validation.clean_title(title)


def _clean_content(content: str) -> str:
    return memory_validation.clean_content(content)


def _clean_capture_content(content: str) -> str:
    return memory_validation.clean_capture_content(content)


def _redact_sensitive_text(content: str) -> str:
    return memory_validation.redact_sensitive_text(content)


def _validate_enum(value: str, allowed: set[str] | dict[str, str], name: str) -> str:
    return memory_validation.validate_enum(value, allowed, name)


def _clean_sources(sources: list[str]) -> list[str]:
    return memory_validation.clean_sources(sources)


def _slugify(title: str) -> str:
    return memory_paths.slugify(title)


def _available_path(path: Path) -> Path:
    return memory_paths.available_path(path)
