"""Capture orchestration with explicit validation and terminal outcomes."""

from __future__ import annotations

from dataclasses import dataclass, replace
import re
from typing import Any, Callable
from .capture_failures import capture_stage

from .memory_capture import (
    PAGE_TYPES,
    SENSITIVE_RE,
    CaptureRequest,
    CaptureValidationError,
    SourceReferences,
)
from .memory_validation import (
    classify_sources,
    clean_capture_content,
    normalize_status,
    redact_sensitive_text,
    validate_enum,
)


PRIVACY_LEVELS = {"public", "personal", "sensitive"}
TRUST_ZONES = {"protected", "canonical", "reviewed", "external", "untrusted"}


@dataclass(frozen=True)
class CapturePorts:
    preserve_source: Callable[..., dict[str, Any]]
    route_review: Callable[..., dict[str, Any]]
    record_source: Callable[..., dict[str, Any]]


def capture_memory(request: CaptureRequest, ports: CapturePorts) -> dict[str, Any]:
    try:
        request, references = _validate_request(request)
    except CaptureValidationError as exc:
        return {
            "action": "rejected",
            "outcome": "rejected_validation",
            "field": exc.field,
            "error": str(exc),
            "degraded": False,
            "degraded_reasons": [],
        }

    if SENSITIVE_RE.search(request.content) or SENSITIVE_RE.search(request.intent):
        review_body = request.content
        if request.intent:
            review_body = f"{review_body}\n\nIntent:\n{request.intent}"
        return _route_review(
            request=request,
            references=references,
            ports=ports,
            title="Sensitive Capture Needs Review",
            body=redact_sensitive_text(review_body),
            page_type=request.page_type or "query",
            status=request.status or "active",
            privacy="sensitive",
            confidence="low",
            decision_reason="Sensitive-looking capture routed to redacted review before original retention.",
            warnings=[],
            routing_reasons=["sensitive_content"],
            duplicate_candidates=[],
            contradiction_candidates=[],
        )

    with capture_stage('retention'):
        evidence = ports.preserve_source(request, references)
    with capture_stage('recording', evidence=evidence):
        return ports.record_source(request=request, references=references, evidence=evidence)


def _validate_request(request: CaptureRequest) -> tuple[CaptureRequest, SourceReferences]:
    if not isinstance(request.purpose, str) or request.purpose not in ('record', 'request_review'):
        raise CaptureValidationError('purpose', 'purpose must be record or request_review')
    try:
        content = clean_capture_content(request.content)
    except ValueError as exc:
        raise CaptureValidationError("content", str(exc)) from exc

    if not isinstance(request.content, str) or len(request.content) > 20000:
        raise CaptureValidationError('content', 'content must be a string of at most 20000 characters')
    if not isinstance(request.intent, str):
        raise CaptureValidationError('intent', 'intent must be a string')
    content, intent = request.content, request.intent
    try:
        privacy = validate_enum(request.privacy, PRIVACY_LEVELS, "privacy")
    except ValueError as exc:
        raise CaptureValidationError("privacy", str(exc)) from exc

    page_type = request.page_type
    if page_type is not None:
        try:
            page_type = validate_enum(page_type, PAGE_TYPES, "page_type")
        except ValueError as exc:
            raise CaptureValidationError("page_type", str(exc)) from exc

    status = request.status
    if status is not None:
        try:
            status = normalize_status(status)
        except ValueError as exc:
            raise CaptureValidationError("status", str(exc)) from exc

    references = classify_sources(
        source_paths=request.source_paths,
        source_uris=request.source_uris,
        legacy_sources=request.legacy_sources,
    )
    metadata = {
        field: _validate_metadata_value(
            getattr(request, field),
            field,
            allow_empty=field
            in {
                "observed_at",
                "valid_from",
                "valid_until",
                "trust_zone",
                "retention",
                "lineage_parent",
            },
        )
        for field in (
            "speaker",
            "speaker_role",
            "scope",
            "observed_at",
            "valid_from",
            "valid_until",
            "trust_zone",
            "retention",
            "lineage_parent",
        )
    }
    if metadata["trust_zone"] and metadata["trust_zone"].casefold() not in TRUST_ZONES:
        raise CaptureValidationError("trust_zone", "invalid trust zone")
    if metadata["retention"] and not (
        metadata["retention"].casefold()
        in {"permanent", "standard", "ephemeral"}
        or re.fullmatch(r"\d+d", metadata["retention"].casefold())
    ):
        raise CaptureValidationError("retention", "invalid retention policy")
    return (
        replace(
            request,
            content=content,
            intent=intent,
            page_type=page_type,
            status=status,
            privacy=privacy,
            **metadata,
        ),
        references,
    )


def _validate_metadata_value(
    value: Any,
    field: str,
    *,
    allow_empty: bool,
) -> str:
    text = str(value or "").strip()
    if not text and not allow_empty:
        raise CaptureValidationError(field, f"{field} must not be empty")
    if "\n" in text or "\r" in text or len(text) > 500:
        raise CaptureValidationError(
            field,
            f"{field} must be a single value up to 500 characters",
        )
    return text


def _route_review(
    *,
    request: CaptureRequest,
    references: SourceReferences,
    ports: CapturePorts,
    degraded: bool = False,
    degraded_reasons: list[str] | None = None,
    capture_evidence: dict[str, Any] | None = None,
    **review: Any,
) -> dict[str, Any]:
    result = ports.route_review(
        request=request,
        references=references,
        source_list=[*references.legacy_projection(), *([capture_evidence["path"]] if capture_evidence else [])],
        **review,
    )
    if capture_evidence is not None:
        result["capture_evidence"] = capture_evidence
    return _decorate_result(
        result,
        "routed_review",
        references=references,
        degraded=degraded,
        degraded_reasons=degraded_reasons,
    )


def _decorate_result(
    result: dict[str, Any],
    outcome: str,
    *,
    references: SourceReferences,
    degraded: bool = False,
    degraded_reasons: list[str] | None = None,
) -> dict[str, Any]:
    decorated = {
        **result,
        "outcome": outcome,
        "degraded": bool(degraded),
        "degraded_reasons": list(degraded_reasons or []),
    }
    if references.legacy_used:
        decorated["deprecations"] = [
            {
                "field": "sources",
                "replacement": ["source_paths", "source_uris"],
            }
        ]
    from .triage_save_events import with_classification
    return with_classification(decorated)
