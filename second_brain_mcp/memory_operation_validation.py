"""Canonical path, payload, privacy, and manifest validation helpers."""

from __future__ import annotations

from .recall_diagnostics import measure_write_step
from datetime import datetime, timezone
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any

from .frontmatter import parse_frontmatter
from .memory_operation_git import current_head, history_in_git, staged_paths_against
from .memory_operation_journal import (
    HISTORY_REL,
    canonical_json,
    read_history_bytes,
    read_manifest,
    sha256,
)
from .memory_validation import redact_sensitive_text
from .sensitive_material import SENSITIVE_RE
from .trust_policy import is_protected_memory


MAX_OPERATION_BYTES = 1024 * 1024


class PreflightConflict(Exception):
    def __init__(self, path: str, reason: str = "expected_hash_mismatch") -> None:
        self.path = path
        self.reason = reason


class OperationRecoveryError(RuntimeError):
    """Raised when pending history conflicts with canonical or Git state."""


def validate_operation_id(operation_id: str) -> None:
    if not isinstance(operation_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", operation_id):
        raise ValueError("operation_id must match [A-Za-z0-9_-]{1,64}")
    if redact_sensitive_text(operation_id) != operation_id:
        raise ValueError("operation_id contains sensitive material")


def validate_operation_kind(kind: str) -> str:
    if not isinstance(kind, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", kind):
        raise ValueError("operation kind is invalid")
    if redact_sensitive_text(kind) != kind:
        raise ValueError("operation kind contains sensitive material")
    return kind


GARDENING_REVIEW_PATHS = {"reviews/inbox.md", "reviews/resolved.md"}


def validate_canonical_path(
    root: Path, raw: str, *, operation_kind: str = ""
) -> str:
    if not isinstance(raw, str) or not raw or "\\" in raw:
        raise ValueError("operation path is invalid")
    if redact_sensitive_text(raw) != raw:
        raise ValueError("operation path contains sensitive material")
    pure = PurePosixPath(raw)
    if pure.is_absolute() or pure.as_posix() != raw or any(part in {"", ".", ".."} for part in pure.parts):
        raise ValueError("operation path is not canonical")
    relative = pure.as_posix()
    if operation_kind == 'capture_review':
        if relative not in {'reviews/inbox.md', 'wiki/log.md'}:
            raise ValueError('capture review must append only to inbox and log')
    is_wiki_page = pure.parts[0] == "wiki" and len(pure.parts) >= 2 and pure.suffix == ".md"
    is_gardening_queue = (
        operation_kind in {"gardening", "undo", "triage", "capture_review"}
        and (relative in GARDENING_REVIEW_PATHS or re.fullmatch(r"reviews/archive/[0-9a-f]{64}\.md", relative))
    )
    if not is_wiki_page and not is_gardening_queue:
        raise ValueError("operation path must identify an allowed canonical Markdown page")
    base = Path(root).resolve()
    target = base.joinpath(*pure.parts)
    current = base
    for part in pure.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("operation path contains a symlink")
    try:
        target.resolve(strict=False).relative_to(base)
    except ValueError as exc:
        raise ValueError("operation path is outside vault") from exc
    return relative


@measure_write_step("preflight")
def prepare_changes(
    root: Path, changes: list[Any], *, operation_kind: str = "", validated_capture_pages=None
) -> list[dict[str, Any]]:
    if not isinstance(changes, list) or len(changes) > 200:
        raise ValueError("operation changes are invalid")
    prepared = []
    seen: set[str] = set()
    total = 0
    for change in changes:
        if not hasattr(change, "path") or not isinstance(change.after, bytes):
            raise ValueError("operation change is invalid")
        path = validate_canonical_path(root, change.path, operation_kind=operation_kind)
        if path in seen:
            raise ValueError("operation contains duplicate paths")
        seen.add(path)
        target = root / path
        if target.exists() and not target.is_file():
            raise ValueError("operation path must identify a regular file")
        before = target.read_bytes() if target.is_file() else None
        expected = change.expected_sha256
        if expected is not None and not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError("expected_sha256 must be a SHA-256 digest or None")
        if (sha256(before) if before is not None else None) != expected:
            raise PreflightConflict(path)
        if before == change.after:
            raise ValueError("operation change does not alter canonical bytes")
        # Capture appends to shared indexes/logs; pre-existing bytes are not input.
        shared_prefix = 0
        if operation_kind == 'capture_review' and before is not None:
            if not change.after.startswith(before):
                raise ValueError('capture review must append without changing existing bytes')
            shared_prefix = len(before)
        if operation_kind == "capture" and before is not None and (path == "wiki/log.md" or path.endswith("/index.md")):
            prefix = before.rstrip()
            if change.after.startswith(prefix):
                shared_prefix = len(prefix)
        limit = MAX_OPERATION_BYTES + shared_prefix
        # A standalone capture can screen these immutable bytes before exclusive
        # admission. Recheck its canonical path, preimage, and every byte here.
        if (operation_kind != 'capture' or validated_capture_pages is None or
                validated_capture_pages.get(path) != (before, change.after)):
            validate_page_content(path, change.after, allow_protected_creation=operation_kind == "capture" and before is None, maximum_bytes=limit)
            if before is not None:
                validate_page_content(path, before, maximum_bytes=max(limit, len(before)) if shared_prefix else limit)
        total += len(change.after) - shared_prefix
        prepared.append({"path": path, "before": before, "after": change.after})
    if total > MAX_OPERATION_BYTES:
        raise ValueError("operation exceeds the 1 MiB transport boundary")
    return prepared


def existing_operation_request_matches(
    root: Path,
    manifest: dict[str, Any],
    kind: str,
    changes: list[Any],
    metadata: dict[str, Any],
) -> tuple[bool, list[str]]:
    if not isinstance(changes, list) or any(not hasattr(item, "path") for item in changes):
        return False, []
    wanted = []
    for change in changes:
        path = validate_canonical_path(root, change.path, operation_kind=kind)
        wanted.append((path, change.expected_sha256 or "", sha256(change.after)))
    recorded = sorted(
        (item["path"], item.get("before_sha256", ""), item["after_sha256"])
        for item in manifest.get("changes", [])
    )
    paths = [path for path, _before, _after in wanted]
    matches = (
        manifest.get("kind") == kind
        and manifest.get("metadata", {}) == metadata
        and sorted(wanted) == recorded
    )
    return matches, paths


def build_manifest(
    operation_id: str,
    kind: str,
    prepared: list[dict[str, Any]],
    metadata: dict[str, Any],
    *, effective_at=None,
) -> tuple[dict[str, Any], str, dict[str, bytes]]:
    blobs: dict[str, bytes] = {}
    entries = []
    for index, item in enumerate(prepared):
        prefix = f"blobs/{index:04d}"
        before = item["before"]
        after = item["after"]
        before_blob = f"{prefix}-before.bin" if before is not None else ""
        after_blob = f"{prefix}-after.bin"
        if before is not None:
            blobs[before_blob] = before
        blobs[after_blob] = after
        entries.append({
            "path": item["path"],
            "before_exists": before is not None,
            "before_sha256": sha256(before) if before is not None else "",
            "after_sha256": sha256(after),
            "before_blob": (HISTORY_REL / operation_id / before_blob).as_posix() if before is not None else "",
            "after_blob": (HISTORY_REL / operation_id / after_blob).as_posix(),
        })
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "operation_id": operation_id,
        "kind": kind,
        "reason": metadata.get("reason", ""),
        "scope": metadata.get("scope", ""),
        "effective_at": metadata.get("effective_at") or effective_at or datetime.now(timezone.utc).isoformat(),
        "metadata": metadata,
        "changes": entries,
    }
    manifest_hash = sha256(canonical_json(manifest))
    manifest["manifest_sha256"] = manifest_hash
    return manifest, manifest_hash, blobs


def safe_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(metadata, dict):
        raise ValueError("operation metadata must be an object")
    try:
        encoded = canonical_json(metadata)
    except (TypeError, ValueError) as exc:
        raise ValueError("operation metadata is invalid") from exc
    if len(encoded) > 16_384:
        raise ValueError("operation metadata is too large")
    text = encoded.decode("utf-8")
    if SENSITIVE_RE.search(text):
        raise ValueError("operation metadata contains sensitive material")
    return json.loads(text)


def validate_page_content(path: str, content: bytes, *, allow_protected_creation: bool = False, maximum_bytes: int = MAX_OPERATION_BYTES) -> None:
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("canonical Markdown must be UTF-8") from exc
    if len(content) > maximum_bytes:
        raise ValueError("canonical Markdown exceeds the 1 MiB transport boundary")
    if SENSITIVE_RE.search(text):
        raise ValueError("canonical Markdown contains sensitive material")
    metadata = parse_frontmatter(text) or {}
    if is_protected_memory(path, metadata) and not allow_protected_creation:
        raise ValueError("protected memories cannot be changed by this operation")


def archive_created_page(content: bytes, operation_id: str) -> bytes:
    from .frontmatter import yaml_scalar

    text = content.decode("utf-8")
    if not text.startswith("---\n"):
        raise ValueError("created page must have frontmatter to archive on undo")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError("created page has invalid frontmatter")
    lines = text[4:end].splitlines()
    remaining = {"status": "archived", "undo_of": operation_id}
    rendered = []
    for line in lines:
        key = line.split(":", 1)[0].strip() if ":" in line else ""
        if key in remaining:
            rendered.append(f"{key}: {yaml_scalar(remaining.pop(key))}")
        else:
            rendered.append(line)
    rendered.extend(f"{key}: {yaml_scalar(value)}" for key, value in remaining.items())
    return ("---\n" + "\n".join(rendered) + text[end:]).encode("utf-8")


def verify_pending_record(root: Path, record: dict[str, Any]) -> bool:
    """Return whether uncommitted history has incomplete bytes to retain privately."""
    operation_id = str(record.get("operation_id", ""))
    validate_operation_id(operation_id)
    if record.get("schema_version") != 1 or not re.fullmatch(r"[0-9a-f]{64}", str(record.get("manifest_sha256", ""))):
        raise OperationRecoveryError("pending operation header is invalid")
    kind = str(record.get("kind", ""))
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", kind):
        raise OperationRecoveryError("pending operation kind is invalid")
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", str(record.get("expected_head", ""))):
        raise OperationRecoveryError("pending operation Git base is invalid")
    try:
        generation_before = int(record["source_generation_before"])
        generation_target = int(record["source_generation_target"])
    except (KeyError, TypeError, ValueError) as exc:
        raise OperationRecoveryError("pending operation generation is invalid") from exc
    if generation_before < 0 or generation_target != generation_before + 1:
        raise OperationRecoveryError("pending operation generation is invalid")
    changes = record.get("changes")
    if not isinstance(changes, list) or not changes:
        raise OperationRecoveryError("pending operation changes are invalid")
    expected_history = {(HISTORY_REL / operation_id / "manifest.json").as_posix()}
    seen_paths: set[str] = set()
    blob_prefix = (HISTORY_REL / operation_id / "blobs").as_posix() + "/"
    for index, item in enumerate(changes):
        if not isinstance(item, dict):
            raise OperationRecoveryError("pending operation change is invalid")
        path = item.get("path")
        try:
            if validate_canonical_path(root, path, operation_kind=kind) != path:
                raise ValueError("noncanonical")
        except (TypeError, ValueError) as exc:
            raise OperationRecoveryError("pending operation path is invalid") from exc
        if path in seen_paths:
            raise OperationRecoveryError("pending operation contains duplicate paths")
        seen_paths.add(path)
        if not isinstance(item.get("before_exists"), bool):
            raise OperationRecoveryError("pending operation preimage is invalid")
        if not re.fullmatch(r"[0-9a-f]{64}", str(item.get("after_sha256", ""))):
            raise OperationRecoveryError("pending operation postimage is invalid")
        if item.get("after_blob") != f"{blob_prefix}{index:04d}-after.bin":
            raise OperationRecoveryError("pending operation blob path is invalid")
        expected_history.add(str(item["after_blob"]))
        if item["before_exists"]:
            if not re.fullmatch(r"[0-9a-f]{64}", str(item.get("before_sha256", ""))):
                raise OperationRecoveryError("pending operation preimage is invalid")
            if item.get("before_blob") != f"{blob_prefix}{index:04d}-before.bin":
                raise OperationRecoveryError("pending operation blob path is invalid")
            expected_history.add(str(item["before_blob"]))
        elif item.get("before_sha256") or item.get("before_blob"):
            raise OperationRecoveryError("pending operation preimage is invalid")

    recorded_history = record.get("history_paths")
    if not isinstance(recorded_history, list) or set(recorded_history) != expected_history:
        raise OperationRecoveryError("pending operation history paths are invalid")
    history_root = root / HISTORY_REL / operation_id
    if history_root.is_symlink():
        raise OperationRecoveryError("pending operation history path is unsafe")
    actual_history: set[str] = set()
    if history_root.exists():
        for path in history_root.rglob("*"):
            if path.is_symlink():
                raise OperationRecoveryError("pending operation history contains a symlink")
            if path.is_file():
                actual_history.add(path.relative_to(root).as_posix())
            elif path != history_root / "blobs" or not path.is_dir():
                raise OperationRecoveryError("pending operation history contains an unexpected entry")
    scratch_paths = {(history_root / subdir / ".preparing").relative_to(root).as_posix()
                     for subdir in ("", "blobs")}
    if actual_history - expected_history - scratch_paths:
        raise OperationRecoveryError("pending operation history contains unexpected files")

    try:
        manifest = read_manifest(root, operation_id)
    except (json.JSONDecodeError, UnicodeDecodeError):
        # Older writers opened manifest.json at its final path before writing it.
        manifest = None
    if manifest is not None:
        scratch = actual_history & scratch_paths
        if scratch:
            manifest_file = history_root / "manifest.json"
            scratch_file = history_root / ".preparing"
            if scratch != {scratch_file.relative_to(root).as_posix()} or not manifest_file.samefile(scratch_file):
                raise OperationRecoveryError("published operation history has unexpected preparation bytes")
        if manifest.get("manifest_sha256") != record.get("manifest_sha256"):
            raise OperationRecoveryError("pending operation manifest hash does not match")
        if manifest.get("changes") != changes:
            raise OperationRecoveryError("pending operation manifest does not match its journal")
        for item in changes:
            read_history_bytes(root, item["after_blob"], item["after_sha256"])
            if item["before_exists"]:
                read_history_bytes(root, item["before_blob"], item["before_sha256"])
        return False

    for item in changes:
        target = root / item["path"]
        if target.exists() and not target.is_file():
            raise OperationRecoveryError("incomplete preparation conflicts with the working tree")
        expected = item["before_sha256"] if item["before_exists"] else None
        current = sha256(target.read_bytes()) if target.is_file() else None
        if current != expected:
            raise OperationRecoveryError("incomplete preparation conflicts with the working tree")
    if not actual_history:
        return False
    history_rel = history_root.relative_to(root).as_posix()
    base = record["expected_head"]
    if (current_head(root) != base or history_in_git(root, base, history_rel)
            or staged_paths_against(root, base, seen_paths)):
        raise OperationRecoveryError("incomplete preparation conflicts with Git state")
    # Without a published manifest no canonical file could have been replaced.
    # Retain all possibly partial bytes, even when a legacy final name is present.
    return True
