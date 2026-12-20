"""Stable, snapshot-bound pagination for the review queue."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from typing import Any


MAX_CURSOR_BYTES = 2048
MAX_PAGE_SIZE = 100
_CURSOR_VERSION = 1
_CURSOR_FIELDS = {"version", "fingerprint", "filter_digest", "offset"}
_HEX_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_BASE64URL = re.compile(r"^[A-Za-z0-9_-]+$")


def _canonical_filter_json(filters: dict[str, Any]) -> bytes:
    if not isinstance(filters, dict):
        raise ValueError("review filters must be an object")
    try:
        return json.dumps(
            filters,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
    except (TypeError, ValueError) as exc:
        raise ValueError("review filters must be JSON serializable") from exc


def _filter_digest(filters: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_filter_json(filters)).hexdigest()


def fingerprint_review_queue(
    inbox_bytes: bytes,
    resolved_bytes: bytes,
    filters: dict[str, Any],
) -> str:
    """Fingerprint both canonical queue files and the effective filters."""
    digest = hashlib.sha256()
    digest.update(b"second-brain-review-queue-v1\0")
    for queue_bytes in (inbox_bytes, resolved_bytes):
        digest.update(len(queue_bytes).to_bytes(8, "big"))
        digest.update(queue_bytes)
    filters_json = _canonical_filter_json(filters)
    digest.update(len(filters_json).to_bytes(8, "big"))
    digest.update(filters_json)
    return digest.hexdigest()


def _encode_cursor(
    *,
    fingerprint: str,
    filter_digest: str,
    offset: int,
) -> str:
    payload = json.dumps(
        {
            "version": _CURSOR_VERSION,
            "fingerprint": fingerprint,
            "filter_digest": filter_digest,
            "offset": offset,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> dict[str, Any]:
    if not isinstance(cursor, str):
        raise ValueError("review cursor must be a string")
    try:
        encoded = cursor.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError("review cursor is malformed") from exc
    if not encoded or len(encoded) > MAX_CURSOR_BYTES:
        raise ValueError("review cursor is malformed or too large")
    if not _BASE64URL.fullmatch(cursor):
        raise ValueError("review cursor is malformed")
    try:
        raw = base64.b64decode(
            encoded + b"=" * (-len(encoded) % 4),
            altchars=b"-_",
            validate=True,
        )
        payload = json.loads(raw.decode("ascii"))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("review cursor is malformed") from exc
    if not isinstance(payload, dict) or set(payload) != _CURSOR_FIELDS:
        raise ValueError("review cursor is malformed")
    if json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("ascii") != raw:
        raise ValueError("review cursor is malformed")
    if isinstance(payload["version"], bool) or not isinstance(payload["version"], int):
        raise ValueError("review cursor version is unsupported")
    if payload["version"] != _CURSOR_VERSION:
        raise ValueError("review cursor version is unsupported")
    if (
        not isinstance(payload["fingerprint"], str)
        or not _HEX_DIGEST.fullmatch(payload["fingerprint"])
    ):
        raise ValueError("review cursor is malformed")
    if (
        not isinstance(payload["filter_digest"], str)
        or not _HEX_DIGEST.fullmatch(payload["filter_digest"])
    ):
        raise ValueError("review cursor is malformed")
    offset = payload["offset"]
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("review cursor offset is invalid")
    return payload


def _unique_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        review_id = str(item.get("review_id") or "")
        if review_id in seen:
            continue
        seen.add(review_id)
        unique.append(item)
    return unique


def paginate_reviews(
    items: list[dict[str, Any]],
    *,
    limit: int,
    cursor: str,
    fingerprint: str,
    filters: dict[str, Any],
) -> dict[str, Any]:
    """Return one stable page and validate any cursor against its snapshot."""
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError("review page limit must be an integer")
    safe_limit = max(1, min(limit, MAX_PAGE_SIZE))
    if not isinstance(fingerprint, str) or not _HEX_DIGEST.fullmatch(fingerprint):
        raise ValueError("review queue fingerprint must be a SHA-256 digest")

    ordered = sorted(
        _unique_items(items),
        key=lambda item: (
            str(item.get("created_at") or ""),
            str(item.get("review_id") or ""),
        ),
    )
    total = len(ordered)
    filter_digest = _filter_digest(filters)
    offset = 0
    if not isinstance(cursor, str):
        raise ValueError("review cursor must be a string")
    if cursor:
        payload = _decode_cursor(cursor)
        if payload["filter_digest"] != filter_digest:
            raise ValueError("review cursor filters do not match")
        if payload["fingerprint"] != fingerprint:
            return {
                "items": [],
                "total": total,
                "next_cursor": "",
                "queue_fingerprint": fingerprint,
                "status": "stale_cursor",
            }
        offset = payload["offset"]
        if offset > total:
            raise ValueError("review cursor offset is out of bounds")

    page_items = ordered[offset : offset + safe_limit]
    next_offset = offset + len(page_items)
    next_cursor = (
        _encode_cursor(
            fingerprint=fingerprint,
            filter_digest=filter_digest,
            offset=next_offset,
        )
        if next_offset < total
        else ""
    )
    return {
        "items": page_items,
        "total": total,
        "next_cursor": next_cursor,
        "queue_fingerprint": fingerprint,
        "status": "ok",
    }
