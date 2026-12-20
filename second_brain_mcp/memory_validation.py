"""Pure validation helpers for memory write and capture inputs."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Iterable
from urllib.parse import urlsplit

from .memory_capture import (
    CONFIDENCE_LEVELS,
    SENSITIVE_RE,
    STATUSES,
    CaptureValidationError,
    SourceReferences,
)


from .sensitive_material import (
    ASSIGNMENT_RE as SENSITIVE_ASSIGNMENT_RE,
    PRIVATE_KEY_RE as SENSITIVE_PRIVATE_KEY_RE,
    TOKEN_RE as SENSITIVE_TOKEN_RE,
)


def validate_enum(value: str, allowed: set[str] | dict[str, str], name: str) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in allowed:
        raise ValueError(f"invalid {name}: {normalized}")
    return normalized


def normalize_status(value: Any) -> str:
    aliases = {
        "complete": "done",
        "completed": "done",
        "finished": "done",
        "resolved": "resolved",
        "in_progress": "active",
        "in progress": "active",
        "parked": "paused",
    }
    normalized = str(value or "").strip().lower()
    return validate_enum(aliases.get(normalized, normalized), STATUSES, "status")


def normalize_confidence(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value >= 0.75:
            return "high"
        if value >= 0.4:
            return "medium"
        return "low"
    normalized = str(value or "").strip().lower()
    try:
        numeric = float(normalized)
    except ValueError:
        numeric = None
    if numeric is not None:
        return normalize_confidence(numeric)
    aliases = {
        "certain": "high",
        "very high": "high",
        "confident": "high",
        "moderate": "medium",
        "normal": "medium",
        "uncertain": "low",
        "weak": "low",
    }
    return validate_enum(aliases.get(normalized, normalized), CONFIDENCE_LEVELS, "confidence")


def redact_sensitive_text(content: str) -> str:
    text = SENSITIVE_PRIVATE_KEY_RE.sub("[redacted sensitive material]", str(content))
    text = SENSITIVE_ASSIGNMENT_RE.sub("[redacted sensitive material]", text)
    text = SENSITIVE_TOKEN_RE.sub("[redacted sensitive material]", text)
    return SENSITIVE_RE.sub("[redacted sensitive material]", text)


def clean_title(title: str) -> str:
    cleaned = " ".join(str(title).split())
    if not cleaned:
        raise ValueError("title is required")
    if len(cleaned) > 120:
        raise ValueError("title is too long")
    if SENSITIVE_RE.search(cleaned):
        raise ValueError("title appears to contain sensitive material")
    return cleaned


MAX_SOURCE_CHARACTERS = 1_000_000


def clean_content(content: str, *, max_characters: int = 20000) -> str:
    text = str(content).strip()
    if not text:
        raise ValueError("content is required")
    if len(text) > max_characters:
        raise ValueError(f"content is too long (maximum {max_characters} characters)")
    if SENSITIVE_RE.search(text):
        raise ValueError("content appears to contain sensitive material")
    return text


def clean_capture_content(content: str) -> str:
    text = str(content).strip()
    if not text:
        raise ValueError("content is required")
    if len(text) > 20000:
        raise ValueError("content is too long")
    return text


def _source_values(values: Iterable[str], field: str) -> list[str]:
    cleaned: list[str] = []
    for source in values:
        value = str(source).strip()
        if not value:
            continue
        if SENSITIVE_RE.search(value):
            raise CaptureValidationError(field, f"{field} contains sensitive material")
        cleaned.append(value)
    return cleaned


def _validate_source_path(value: str, field: str) -> str:
    parsed = urlsplit(value)
    path = Path(value)
    if (
        parsed.scheme
        or parsed.netloc
        or path.is_absolute()
        or value in {".", ".."}
        or ".." in path.parts
        or "\\" in value
        or "\x00" in value
    ):
        raise CaptureValidationError(field, f"{field} must contain repository-relative paths")
    return value


def _validate_source_uri(value: str, field: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise CaptureValidationError(field, f"{field} must contain http or https URLs with a hostname")
    return value


def classify_sources(
    *,
    source_paths: Iterable[str] = (),
    source_uris: Iterable[str] = (),
    legacy_sources: Iterable[str] = (),
) -> SourceReferences:
    tagged: list[tuple[str, str]] = []
    tagged.extend(
        ("path", _validate_source_path(value, "source_paths"))
        for value in _source_values(source_paths, "source_paths")
    )
    tagged.extend(
        ("uri", _validate_source_uri(value, "source_uris"))
        for value in _source_values(source_uris, "source_uris")
    )

    legacy_values = _source_values(legacy_sources, "sources")
    for value in legacy_values:
        parsed = urlsplit(value)
        if parsed.scheme or parsed.netloc:
            tagged.append(("uri", _validate_source_uri(value, "sources")))
        else:
            tagged.append(("path", _validate_source_path(value, "sources")))

    paths: list[str] = []
    uris: list[str] = []
    seen: set[tuple[str, str]] = set()
    for kind, value in tagged:
        key = (kind, value)
        if key in seen:
            continue
        seen.add(key)
        if kind == "path":
            paths.append(value)
        else:
            uris.append(value)

    available = 20
    selected_paths = paths[:available]
    available -= len(selected_paths)
    selected_uris = uris[:available]
    return SourceReferences(
        paths=tuple(selected_paths),
        uris=tuple(selected_uris),
        legacy_used=bool(legacy_values),
    )


def clean_sources(sources: list[str]) -> list[str]:
    """Compatibility projection for callers using the legacy mixed source list."""
    cleaned: list[str] = []
    for source in sources:
        value = str(source).strip()
        if not value:
            continue
        if value.startswith("/") or ".." in Path(value).parts:
            raise ValueError("sources must be vault-relative paths or URLs")
        if SENSITIVE_RE.search(value):
            raise ValueError("source appears to contain sensitive material")
        cleaned.append(value)
    return cleaned[:20]


def clean_metadata_value(
    value: Any,
    field: str,
    *,
    allow_empty: bool = False,
) -> str:
    text = str(value or "").strip()
    if not text and not allow_empty:
        raise ValueError(f"{field} must not be empty")
    if "\n" in text or "\r" in text or len(text) > 500:
        raise ValueError(f"{field} must be a single value up to 500 characters")
    return text
