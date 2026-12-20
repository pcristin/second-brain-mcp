"""Vault snapshot and bounded pagination for read-only garden previews."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Callable

from .gardening_context import GardeningMutationContext

from .memory_gardener import build_proposals, canonical_json, sha256_bytes
from .review_pagination import fingerprint_review_queue


MAX_GARDEN_ITEMS = 5
GARDEN_REVIEW_PAGE_SIZE = 100
MAX_GARDEN_REVIEW_PAGES = 100
MAX_GARDEN_DOCUMENTS = 10_000
MAX_GARDEN_CURSOR_BYTES = 2048
MAX_MCP_TOOL_RESPONSE_BYTES = 1024 * 1024
MCP_JSON_RPC_ENVELOPE_RESERVE_BYTES = 64 * 1024


def _garden_mcp_response_upper_bound_bytes(result: dict[str, Any]) -> int:
    """Bound ToolExecutionResult serialization plus its outer MCP envelope."""
    text_content = json.dumps(result, ensure_ascii=False)
    wire_result = {
        "content": [{"type": "text", "text": text_content}],
        "isError": False,
        "structuredContent": result,
    }
    tool_result_bytes = len(
        json.dumps(wire_result, ensure_ascii=True).encode("ascii")
    )
    return tool_result_bytes + MCP_JSON_RPC_ENVELOPE_RESERVE_BYTES


class _SnapshotChanged(Exception):
    pass


class GardeningService:
    """Read previews with explicit snapshot, review, path and mutation ports."""

    def __init__(self, *, root: Path,
                 read_snapshot: Callable[[], AbstractContextManager[int]],
                 mutation_lock: Callable[[], AbstractContextManager[None]],
                 safe_path: Callable[..., Path], list_reviews: Callable[..., dict[str, Any]],
                 mutation: GardeningMutationContext | None = None):
        self.root = root
        self.read_snapshot = read_snapshot
        self.mutation_lock = mutation_lock
        self.safe_path = safe_path
        self.list_reviews = list_reviews
        self.mutation = mutation

    def apply_gardening(
        self, *, proposals: list[dict[str, Any]], operation_id: str
    ) -> dict[str, Any]:
        """Apply selected server-issued previews through recoverable operations."""
        from .gardening_actions import apply_gardening

        if self.mutation is None:
            raise ValueError("gardening writes are disabled")
        return apply_gardening(self.mutation, proposals=proposals, operation_id=operation_id)

    def garden_memory(
        self,
        scope: str = "",
        limit: int = 5,
        cursor: str = "",
        *, snapshot_hook: Callable[[str], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Return up to five deterministic, evidence-backed change previews."""
        if not isinstance(scope, str):
            raise ValueError("scope must be a string")
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        if not isinstance(cursor, str):
            raise ValueError("cursor must be a string")
        selected_scope = scope.strip()
        safe_limit = max(1, min(limit, MAX_GARDEN_ITEMS))
        warnings: list[str] = []
        snapshot = None
        for attempt in range(2):
            try:
                snapshot = (snapshot_hook or self._garden_snapshot)(selected_scope)
                break
            except _SnapshotChanged:
                if attempt == 0:
                    warnings.append("snapshot_retried")
                    continue
                warnings.extend(("snapshot_changed_twice", "restart_snapshot"))
                return {
                    "proposals": [],
                    "scanned": {"documents": 0, "reviews": 0, "review_pages": 0},
                    "total_candidates": 0,
                    "next_cursor": "",
                    "snapshot_hash": "",
                    "warnings": warnings,
                }
            except (OSError, ValueError, RuntimeError):
                return {
                    "proposals": [],
                    "scanned": {"documents": 0, "reviews": 0, "review_pages": 0},
                    "total_candidates": 0,
                    "next_cursor": "",
                    "snapshot_hash": "",
                    "warnings": ["snapshot_unavailable"],
                }
        assert snapshot is not None
        warnings.extend(snapshot["warnings"])
        pages = snapshot["pages"]
        queue_items = snapshot["queue_items"]
        proposals, preview_conflict = build_proposals(
            scope=selected_scope,
            pages=pages,
            queue_items=queue_items,
            inbox_bytes=snapshot["inbox_bytes"],
            resolved_bytes=snapshot["resolved_bytes"],
            inbox_exists=snapshot["inbox_exists"],
            resolved_exists=snapshot["resolved_exists"],
            all_page_paths=snapshot["all_page_paths"],
        )
        if preview_conflict:
            warnings.append("proposal_preview_unavailable")
        if snapshot["documents_truncated"]:
            warnings.append("document_scan_truncated")
        if snapshot["documents_truncated"] or "document_unreadable" in warnings:
            proposals = []
        if snapshot["reviews_truncated"]:
            warnings.extend(("review_scan_truncated", "restart_snapshot"))
            proposals = []
        snapshot_hash = self._garden_snapshot_hash(snapshot, selected_scope, proposals)
        offset = 0
        if cursor:
            decoded = self._decode_garden_cursor(cursor)
            if decoded["scope"] != selected_scope:
                raise ValueError("garden cursor does not match scope")
            if decoded["snapshot_hash"] != snapshot_hash:
                warnings.append("stale_cursor")
                return {
                    "proposals": [],
                    "scanned": snapshot["scanned"],
                    "total_candidates": len(proposals),
                    "next_cursor": "",
                    "snapshot_hash": snapshot_hash,
                    "warnings": warnings,
                }
            offset = decoded["offset"]
            if offset > len(proposals):
                raise ValueError("garden cursor offset is out of bounds")
        selected, next_offset, overlap_deferred = self._garden_proposal_page(
            proposals,
            offset=offset,
            limit=safe_limit,
        )
        if overlap_deferred:
            warnings.append("overlapping_targets_deferred")

        def make_response() -> dict[str, Any]:
            next_cursor = ""
            if next_offset < len(proposals):
                token = self._encode_garden_cursor(
                    snapshot_hash, selected_scope, next_offset
                )
                if len(token) > MAX_GARDEN_CURSOR_BYTES:
                    if "continuation_unavailable" not in warnings:
                        warnings.append("continuation_unavailable")
                else:
                    next_cursor = token
                if not next_cursor and "continuation_unavailable" not in warnings:
                    warnings.append("continuation_unavailable")
            return {
                "proposals": list(selected),
                "scanned": snapshot["scanned"],
                "total_candidates": len(proposals),
                "next_cursor": next_cursor,
                "snapshot_hash": snapshot_hash,
                "warnings": list(warnings),
            }

        while True:
            response = make_response()
            if (
                _garden_mcp_response_upper_bound_bytes(response)
                <= MAX_MCP_TOOL_RESPONSE_BYTES
            ):
                return response
            if len(selected) > 1:
                selected.pop()
                next_offset -= 1
                if "response_page_reduced" not in warnings:
                    warnings.append("response_page_reduced")
                continue
            if selected:
                selected.clear()
                next_offset = offset + 1
                if "proposal_omitted_response_limit" not in warnings:
                    warnings.append("proposal_omitted_response_limit")
                continue
            return {
                "proposals": [],
                "scanned": snapshot["scanned"],
                "total_candidates": len(proposals),
                "next_cursor": "",
                "snapshot_hash": snapshot_hash,
                "warnings": ["response_limit_unavailable"],
            }

    def _garden_snapshot(self, scope: str, *, review_page_hook: Callable | None = None) -> dict[str, Any]:
        review_page = review_page_hook or self._garden_review_page
        wiki = self.root / "wiki"
        documents: list[dict[str, Any]] = []
        warnings: list[str] = []
        with self.read_snapshot() as source_generation:
            all_paths = (
                sorted(path for path in wiki.rglob("*.md") if not path.is_symlink())
                if wiki.is_dir()
                else []
            )
            selected_paths = all_paths[:MAX_GARDEN_DOCUMENTS]
            for path in selected_paths:
                relative = path.relative_to(self.root).as_posix()
                try:
                    raw = self.safe_path(relative).read_bytes()
                    text = raw.decode("utf-8")
                except (OSError, UnicodeDecodeError, ValueError):
                    if "document_unreadable" not in warnings:
                        warnings.append("document_unreadable")
                    continue
                documents.append(
                    {
                        "path": relative,
                        "text": text,
                        "content_sha256": sha256_bytes(raw),
                    }
                )
            first_page, inbox_bytes, resolved_bytes, inbox_exists, resolved_exists, queue_fp = (
                review_page("", include_raw=True)
            )
            if first_page["status"] != "ok":
                raise _SnapshotChanged
            if first_page["queue_fingerprint"] != queue_fp:
                raise _SnapshotChanged
            queue_items = list(first_page["items"])
            cursor = str(first_page.get("next_cursor", ""))
            page_count = 1
            while cursor and page_count < MAX_GARDEN_REVIEW_PAGES:
                page, _, _, _, _, next_fp = review_page(cursor, include_raw=False)
                if (
                    page["status"] != "ok"
                    or page["queue_fingerprint"] != queue_fp
                    or next_fp != queue_fp
                ):
                    raise _SnapshotChanged
                queue_items.extend(page["items"])
                cursor = str(page.get("next_cursor", ""))
                page_count += 1
                with self.read_snapshot() as current_generation:
                    if current_generation != source_generation:
                        raise _SnapshotChanged
        with self.read_snapshot() as current_generation:
            if current_generation != source_generation:
                raise _SnapshotChanged
        return {
            "source_generation": source_generation,
            "pages": documents,
            "all_page_paths": {path.relative_to(self.root).as_posix() for path in all_paths},
            "documents_truncated": len(all_paths) > MAX_GARDEN_DOCUMENTS,
            "queue_items": queue_items,
            "inbox_bytes": inbox_bytes,
            "resolved_bytes": resolved_bytes,
            "inbox_exists": inbox_exists,
            "resolved_exists": resolved_exists,
            "queue_fingerprint": queue_fp,
            "reviews_truncated": bool(cursor),
            "scanned": {
                "documents": len(selected_paths),
                "reviews": len(queue_items),
                "review_pages": page_count,
            },
            "warnings": warnings,
        }

    def _garden_review_page(self, cursor: str, *, include_raw: bool):
        for relative in ("reviews/inbox.md", "reviews/resolved.md"):
            if (self.root / relative).is_symlink():
                raise ValueError("review queue path is not a regular file")
        with self.read_snapshot() as generation:
            with self.mutation_lock():
                page = self.list_reviews(
                    status="all",
                    limit=GARDEN_REVIEW_PAGE_SIZE,
                    include_raw=include_raw,
                    cursor=cursor,
                )
                if include_raw:
                    inbox_path = self.safe_path("reviews/inbox.md", must_exist=False)
                    resolved_path = self.safe_path("reviews/resolved.md", must_exist=False)
                    inbox_exists = inbox_path.is_file()
                    resolved_exists = resolved_path.is_file()
                    inbox_bytes = inbox_path.read_bytes() if inbox_exists else b""
                    resolved_bytes = resolved_path.read_bytes() if resolved_exists else b""
                    from .review_archive import read_archives
                    archived_bytes = read_archives(self.root)
                    queue_fp = fingerprint_review_queue(
                        inbox_bytes,
                        resolved_bytes + (b"\0" + archived_bytes if archived_bytes else b""),
                        {"review_id": "", "status": "all"},
                    )
                else:
                    inbox_bytes = resolved_bytes = b""
                    inbox_exists = resolved_exists = False
                    queue_fp = str(page.get("queue_fingerprint", ""))
        return page, inbox_bytes, resolved_bytes, inbox_exists, resolved_exists, queue_fp

    @staticmethod
    def _garden_snapshot_hash(
        snapshot: dict[str, Any],
        scope: str,
        proposals: list[dict[str, Any]],
    ) -> str:
        value = {
            "version": 1,
            "scope": scope,
            "source_generation": snapshot["source_generation"],
            "queue_fingerprint": snapshot["queue_fingerprint"],
            "review_targets": {
                "reviews/inbox.md": (
                    hashlib.sha256(snapshot["inbox_bytes"]).hexdigest()
                    if snapshot["inbox_exists"]
                    else None
                ),
                "reviews/resolved.md": (
                    hashlib.sha256(snapshot["resolved_bytes"]).hexdigest()
                    if snapshot["resolved_exists"]
                    else None
                ),
            },
            "documents": [
                [item["path"], item["content_sha256"]] for item in snapshot["pages"]
            ],
            "proposals": [[item["proposal_id"], item["payload_hash"]] for item in proposals],
        }
        return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()

    @staticmethod
    def _garden_proposal_page(
        proposals: list[dict[str, Any]],
        *,
        offset: int,
        limit: int,
    ) -> tuple[list[dict[str, Any]], int, bool]:
        selected: list[dict[str, Any]] = []
        selected_targets: set[str] = set()
        position = offset
        overlap_deferred = False
        while position < len(proposals) and len(selected) < limit:
            proposal = proposals[position]
            targets = set(proposal["targets"])
            if selected and selected_targets.intersection(targets):
                overlap_deferred = True
                break
            selected.append(proposal)
            selected_targets.update(targets)
            position += 1
        return selected, position, overlap_deferred

    @staticmethod
    def _encode_garden_cursor(snapshot_hash: str, scope: str, offset: int) -> str:
        raw = canonical_json(
            {"version": 1, "snapshot_hash": snapshot_hash, "scope": scope, "offset": offset}
        ).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    @staticmethod
    def _decode_garden_cursor(cursor: str) -> dict[str, Any]:
        if (
            not cursor
            or len(cursor) > MAX_GARDEN_CURSOR_BYTES
            or not re.fullmatch(r"[A-Za-z0-9_-]+", cursor)
        ):
            raise ValueError("garden cursor is malformed")
        try:
            encoded = cursor.encode("ascii")
            raw = base64.b64decode(
                encoded + b"=" * (-len(encoded) % 4),
                altchars=b"-_",
                validate=True,
            )
            value = json.loads(raw.decode("utf-8"))
        except (
            UnicodeEncodeError,
            binascii.Error,
            UnicodeDecodeError,
            json.JSONDecodeError,
        ) as exc:
            raise ValueError("garden cursor is malformed") from exc
        if canonical_json(value).encode("utf-8") != raw or not isinstance(value, dict):
            raise ValueError("garden cursor is malformed")
        if set(value) != {"version", "snapshot_hash", "scope", "offset"}:
            raise ValueError("garden cursor is malformed")
        if value["version"] != 1 or isinstance(value["version"], bool):
            raise ValueError("garden cursor version is unsupported")
        if (
            not isinstance(value["snapshot_hash"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", value["snapshot_hash"])
            or not isinstance(value["scope"], str)
            or isinstance(value["offset"], bool)
            or not isinstance(value["offset"], int)
            or value["offset"] < 0
        ):
            raise ValueError("garden cursor is malformed")
        return value
