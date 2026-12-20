"""Strict validation for persisted connector event envelopes."""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

from .connector_events import (
    ACCEPTED_FIELDS,
    EVENT_SCHEMA_VERSION,
    MAX_CONNECTOR_LENGTH,
    MAX_EVENT_ID_LENGTH,
    MAX_METADATA_KEY_LENGTH,
    MAX_METADATA_KEYS,
    MAX_SOURCE_PATH_LENGTH,
    MAX_SOURCE_URI_LENGTH,
    NAME_RE,
    PRIVACY_LEVELS,
    PROJECTION_VERSION,
    QUARANTINE_FIELDS,
    SUPPORTED_CONTENT_TYPES,
    _metadata,
    _name,
    _optional_text,
    _text,
    _timestamp,
    _title,
    accepted_event_rel,
    connector_projection_paths,
    envelope_hash,
    event_key,
    payload_hash,
    quarantine_event_rel,
)


HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
QUARANTINE_REASONS = {
    "event_id_payload_conflict",
    "payload_too_large",
    "sensitive_content",
    "unsafe_source_provenance",
    "unsupported_content_type",
}


def load_envelope(path: Path) -> dict[str, Any]:
    _reject_storage_symlinks(path)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"invalid connector event envelope: {type(exc).__name__}"
        ) from exc
    if not isinstance(value, dict):
        raise ValueError("connector event envelope must be an object")
    if value.get("schema_version") != EVENT_SCHEMA_VERSION:
        raise ValueError("connector event envelope schema is unsupported")
    if value.get("projection_version") != PROJECTION_VERSION:
        raise ValueError("connector event projection version is unsupported")
    expected = (
        ACCEPTED_FIELDS
        if value.get("status") == "accepted"
        else QUARANTINE_FIELDS
        if value.get("status") == "quarantined"
        else set()
    )
    if not expected or set(value) != expected:
        raise ValueError("connector event envelope fields are invalid")
    _validate_envelope(value)
    _validate_storage_path(path, value)
    return value


def _reject_storage_symlinks(path: Path) -> None:
    raw_indexes = [
        index
        for index, part in enumerate(path.parts)
        if part == "raw"
    ]
    if not raw_indexes:
        raise ValueError("connector envelope storage path is invalid")
    start = raw_indexes[-1]
    for end in range(start + 1, len(path.parts) + 1):
        candidate = Path(*path.parts[:end])
        if candidate.is_symlink():
            raise ValueError(
                "connector envelope storage path contains symlink"
            )


def _validate_envelope(value: dict[str, Any]) -> None:
    connector = _name(
        value["connector"],
        "connector",
        MAX_CONNECTOR_LENGTH,
    )
    event_id = _text(
        value["event_id"],
        "event_id",
        MAX_EVENT_ID_LENGTH,
    )
    _name(value["event_type"], "event_type", 128)
    _timestamp(value["received_at"], "received_at")
    _timestamp(value["observed_at"], "observed_at")
    if value["event_key"] != event_key(connector, event_id):
        raise ValueError("connector event identity is invalid")
    for field in ("payload_hash", "envelope_hash", "content_hash"):
        if field in value and (
            not isinstance(value[field], str)
            or not HASH_RE.fullmatch(value[field])
        ):
            raise ValueError(f"{field} is invalid")
    if value["status"] == "accepted":
        _validate_accepted(value)
    else:
        _validate_quarantine(value)
    if value["envelope_hash"] != envelope_hash(value):
        raise ValueError("connector envelope hash is invalid")


def _validate_accepted(value: dict[str, Any]) -> None:
    if _title(value["title"]) != value["title"]:
        raise ValueError("accepted title is not canonical")
    if (
        not isinstance(value["content_type"], str)
        or value["content_type"] not in SUPPORTED_CONTENT_TYPES
    ):
        raise ValueError("accepted content type is invalid")
    if (
        not isinstance(value["privacy"], str)
        or value["privacy"] not in PRIVACY_LEVELS
    ):
        raise ValueError("accepted privacy is invalid")
    _optional_text(
        value["source_uri"],
        "source_uri",
        MAX_SOURCE_URI_LENGTH,
    )
    _optional_text(
        value["source_path"],
        "source_path",
        MAX_SOURCE_PATH_LENGTH,
    )
    if _metadata(value["metadata"]) != value["metadata"]:
        raise ValueError("accepted metadata is invalid")
    if value["payload_hash"] != payload_hash(value):
        raise ValueError("accepted payload hash is invalid")
    _vault_path(
        value["raw_path"],
        "raw_path",
        {("raw", "inbox"), ("raw", "sources")},
    )
    _vault_path(
        value["summary_path"],
        "summary_path",
        {("wiki", "sources")},
    )
    expected_raw, expected_summary = connector_projection_paths(
        value,
        value["received_at"],
    )
    if (
        value["raw_path"] != expected_raw
        or value["summary_path"] != expected_summary
    ):
        raise ValueError("accepted projection paths are invalid")


def _validate_quarantine(value: dict[str, Any]) -> None:
    if (
        not isinstance(value["quarantine_reason"], str)
        or value["quarantine_reason"] not in QUARANTINE_REASONS
    ):
        raise ValueError("quarantine reason is invalid")
    keys = value["metadata_keys"]
    if (
        not isinstance(keys, list)
        or len(keys) > MAX_METADATA_KEYS
        or any(
            not isinstance(key, str)
            or len(key) > MAX_METADATA_KEY_LENGTH
            or not NAME_RE.fullmatch(key)
            for key in keys
        )
        or keys != sorted(set(keys))
    ):
        raise ValueError("quarantine metadata keys are invalid")


def _vault_path(
    value: Any,
    field: str,
    prefixes: set[tuple[str, str]],
) -> None:
    text = _text(value, field, MAX_SOURCE_PATH_LENGTH)
    path = PurePosixPath(text)
    if (
        path.is_absolute()
        or ".." in path.parts
        or "\\" in text
        or path.suffix != ".md"
        or path.parts[:2] not in prefixes
        or path.as_posix() != text
    ):
        raise ValueError(f"{field} is unsafe")


def _validate_storage_path(
    path: Path,
    value: dict[str, Any],
) -> None:
    expected = (
        accepted_event_rel(value)
        if value["status"] == "accepted"
        else quarantine_event_rel(
            value,
            value["quarantine_reason"],
        )
    )
    expected_parts = PurePosixPath(expected).parts
    if tuple(path.parts[-len(expected_parts) :]) != expected_parts:
        raise ValueError("connector envelope storage path is invalid")
