"""Pure normalization and persistence helpers for connector events."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


EVENT_SCHEMA_VERSION = "1"
PROJECTION_VERSION = "1"
MAX_CONNECTOR_LENGTH = 64
MAX_EVENT_ID_LENGTH = 512
MAX_TITLE_LENGTH = 120
MAX_SOURCE_URI_LENGTH = 4096
MAX_SOURCE_PATH_LENGTH = 1024
MAX_METADATA_KEYS = 32
MAX_METADATA_KEY_LENGTH = 64
MAX_METADATA_VALUE_LENGTH = 1024
MAX_CONTENT_BYTES = 2 * 1024 * 1024
SUPPORTED_CONTENT_TYPES = {
    "application/json",
    "text/html",
    "text/markdown",
    "text/plain",
}
PRIVACY_LEVELS = {"personal", "public", "sensitive"}
NAME_RE = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*$")

ACCEPTED_FIELDS = {
    "schema_version",
    "projection_version",
    "status",
    "received_at",
    "connector",
    "event_id",
    "event_type",
    "event_key",
    "payload_hash",
    "envelope_hash",
    "content_hash",
    "observed_at",
    "title",
    "content_type",
    "source_uri",
    "source_path",
    "privacy",
    "metadata",
    "raw_path",
    "summary_path",
}
QUARANTINE_FIELDS = {
    "schema_version",
    "projection_version",
    "status",
    "received_at",
    "connector",
    "event_id",
    "event_type",
    "event_key",
    "payload_hash",
    "envelope_hash",
    "observed_at",
    "quarantine_reason",
    "metadata_keys",
}


def normalize_event(arguments: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(arguments, dict):
        raise ValueError("connector event must be an object")
    connector = _name(arguments.get("connector"), "connector", 64)
    event_id = _text(
        arguments.get("event_id"),
        "event_id",
        MAX_EVENT_ID_LENGTH,
    )
    event_type = _name(
        arguments.get("event_type"),
        "event_type",
        128,
    )
    observed_at = _timestamp(arguments.get("observed_at"), "observed_at")
    title = _title(arguments.get("title"))
    content = _text(arguments.get("content"), "content", None)
    content_type = str(
        arguments.get("content_type") or "text/plain"
    ).strip().lower()
    privacy = str(arguments.get("privacy") or "personal").strip().lower()
    if privacy not in PRIVACY_LEVELS:
        raise ValueError("privacy is invalid")
    source_uri = _optional_text(
        arguments.get("source_uri"),
        "source_uri",
        MAX_SOURCE_URI_LENGTH,
    )
    source_path = _optional_text(
        arguments.get("source_path"),
        "source_path",
        MAX_SOURCE_PATH_LENGTH,
    )
    metadata = _metadata(arguments.get("metadata") or {})
    normalized = {
        "schema_version": EVENT_SCHEMA_VERSION,
        "connector": connector,
        "event_id": event_id,
        "event_type": event_type,
        "observed_at": observed_at,
        "title": title,
        "content": content,
        "content_type": content_type,
        "source_uri": source_uri,
        "source_path": source_path,
        "privacy": privacy,
        "metadata": metadata,
    }
    normalized["event_key"] = event_key(connector, event_id)
    normalized["content_hash"] = _sha256(content)
    normalized["payload_hash"] = payload_hash(normalized)
    if len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
        reason = "payload_too_large"
    elif content_type not in SUPPORTED_CONTENT_TYPES:
        reason = "unsupported_content_type"
    else:
        reason = ""
    normalized["quarantine_reason"] = reason
    return normalized


def normalize_identity(
    connector: Any,
    event_id: Any,
) -> dict[str, str]:
    safe_connector = _name(
        connector,
        "connector",
        MAX_CONNECTOR_LENGTH,
    )
    safe_event_id = _text(
        event_id,
        "event_id",
        MAX_EVENT_ID_LENGTH,
    )
    return {
        "connector": safe_connector,
        "event_id": safe_event_id,
        "event_key": event_key(safe_connector, safe_event_id),
    }


def event_key(connector: str, event_id: str) -> str:
    value = f"{connector}\0{event_id}".encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def payload_hash(event: dict[str, Any]) -> str:
    payload = {
        key: event[key]
        for key in (
            "schema_version",
            "connector",
            "event_id",
            "event_type",
            "observed_at",
            "title",
            "content_hash",
            "content_type",
            "source_uri",
            "source_path",
            "privacy",
            "metadata",
        )
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def envelope_hash(envelope: dict[str, Any]) -> str:
    payload = {
        key: value
        for key, value in envelope.items()
        if key != "envelope_hash"
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def accepted_event_rel(event: dict[str, Any]) -> str:
    return (
        f"raw/events/{event['connector']}/"
        f"{event['event_key']}.json"
    )


def quarantine_event_rel(
    event: dict[str, Any],
    reason: str,
) -> str:
    del reason
    prefix = str(event["payload_hash"]).removeprefix("sha256:")
    return (
        "raw/quarantine/connector-events/"
        f"{event['connector']}/{event['event_key']}-{prefix}.json"
    )


def connector_projection_paths(
    event: dict[str, Any],
    received_at: str,
) -> tuple[str, str]:
    date = _timestamp(received_at, "received_at")[:10]
    slug = f"{event['connector']}-{event['event_key']}"
    raw_folder = (
        "inbox" if event["privacy"] == "sensitive" else "sources"
    )
    return (
        f"raw/{raw_folder}/{date}-{slug}.md",
        f"wiki/sources/{date}-{slug}.md",
    )


def accepted_envelope(
    event: dict[str, Any],
    *,
    raw_path: str,
    summary_path: str,
    received_at: str | None = None,
) -> dict[str, Any]:
    envelope = {
        "schema_version": EVENT_SCHEMA_VERSION,
        "projection_version": PROJECTION_VERSION,
        "status": "accepted",
        "received_at": received_at or utc_now(),
        "connector": event["connector"],
        "event_id": event["event_id"],
        "event_type": event["event_type"],
        "event_key": event["event_key"],
        "payload_hash": event["payload_hash"],
        "content_hash": event["content_hash"],
        "observed_at": event["observed_at"],
        "title": event["title"],
        "content_type": event["content_type"],
        "source_uri": event["source_uri"],
        "source_path": event["source_path"],
        "privacy": event["privacy"],
        "metadata": event["metadata"],
        "raw_path": raw_path,
        "summary_path": summary_path,
    }
    envelope["envelope_hash"] = envelope_hash(envelope)
    return envelope


def quarantine_envelope(
    event: dict[str, Any],
    reason: str,
    *,
    received_at: str | None = None,
) -> dict[str, Any]:
    envelope = {
        "schema_version": EVENT_SCHEMA_VERSION,
        "projection_version": PROJECTION_VERSION,
        "status": "quarantined",
        "received_at": received_at or utc_now(),
        "connector": event["connector"],
        "event_id": event["event_id"],
        "event_type": event["event_type"],
        "event_key": event["event_key"],
        "payload_hash": event["payload_hash"],
        "observed_at": event["observed_at"],
        "quarantine_reason": reason,
        "metadata_keys": list(event["metadata"]),
    }
    envelope["envelope_hash"] = envelope_hash(envelope)
    return envelope


def load_envelope(path: Path) -> dict[str, Any]:
    from .connector_envelope_validation import load_envelope as load

    return load(path)


def status_projection(
    envelope: dict[str, Any],
    *,
    event_path: str = "",
) -> dict[str, Any]:
    return {
        "found": True,
        "schema_version": envelope["schema_version"],
        "projection_version": envelope["projection_version"],
        "status": envelope["status"],
        "connector": envelope["connector"],
        "event_id": envelope["event_id"],
        "event_key": envelope["event_key"],
        "payload_hash": envelope["payload_hash"],
        "received_at": envelope["received_at"],
        "observed_at": envelope["observed_at"],
        "event_path": event_path,
        "raw_path": envelope.get("raw_path", ""),
        "summary_path": envelope.get("summary_path", ""),
        "quarantine_reason": envelope.get("quarantine_reason", ""),
    }


def missing_status(identity: dict[str, str]) -> dict[str, Any]:
    return {
        "found": False,
        "schema_version": EVENT_SCHEMA_VERSION,
        "projection_version": PROJECTION_VERSION,
        "status": "missing",
        "connector": identity["connector"],
        "event_id": identity["event_id"],
        "event_key": identity["event_key"],
        "payload_hash": "",
        "received_at": "",
        "observed_at": "",
        "event_path": "",
        "raw_path": "",
        "summary_path": "",
        "quarantine_reason": "",
    }


def atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
    )
    temp = Path(temp_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(
                value,
                handle,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _sha256(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _name(value: Any, field: str, maximum: int) -> str:
    text = _text(value, field, maximum)
    if not NAME_RE.fullmatch(text):
        raise ValueError(f"{field} has an invalid format")
    return text


def _text(value: Any, field: str, maximum: int | None) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    text = value.strip()
    if not text:
        raise ValueError(f"{field} must not be empty")
    if maximum is not None and len(text) > maximum:
        raise ValueError(f"{field} is too long")
    return text


def _timestamp(value: Any, field: str) -> str:
    text = _text(value, field, 64)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be an RFC3339 timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a timezone")
    return (
        parsed.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _title(value: Any) -> str:
    text = " ".join(_text(value, "title", None).split())
    if len(text) > MAX_TITLE_LENGTH:
        raise ValueError("title is too long")
    return text


def _optional_text(value: Any, field: str, maximum: int) -> str:
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    text = value.strip()
    if len(text) > maximum:
        raise ValueError(f"{field} is too long")
    return text


def _metadata(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or len(value) > MAX_METADATA_KEYS:
        raise ValueError("metadata must be a bounded object")
    normalized = {}
    for key in sorted(value):
        if (
            not isinstance(key, str)
            or not key
            or len(key) > MAX_METADATA_KEY_LENGTH
            or not NAME_RE.fullmatch(key)
        ):
            raise ValueError("metadata key is invalid")
        item = value[key]
        if isinstance(item, (dict, list, tuple)):
            raise ValueError("metadata values must be JSON scalars")
        if isinstance(item, float) and not math.isfinite(item):
            raise ValueError("metadata number must be finite")
        if not isinstance(item, (str, int, float, bool, type(None))):
            raise ValueError("metadata values must be JSON scalars")
        encoded_length = (
            len(item)
            if isinstance(item, str)
            else len(json.dumps(item, ensure_ascii=False))
        )
        if encoded_length > MAX_METADATA_VALUE_LENGTH:
            raise ValueError("metadata value is too long")
        normalized[key] = item
    return normalized
