"""Durable private write-ahead records and Git-tracked operation history."""

from __future__ import annotations

from .recall_diagnostics import measure_write_step
import errno
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import uuid
from typing import Any


PENDING_REL = Path(".second-brain-cache/memory-operations/pending")
HISTORY_REL = Path("raw/memory-operations")


def canonical_json(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")


def sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def pending_path(root: Path, operation_id: str) -> Path:
    return Path(root) / PENDING_REL / f"{operation_id}.json"


def load_pending(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("pending operation record is invalid")
    return value


def write_pending(root: Path, operation_id: str, record: dict[str, Any]) -> Path:
    path = pending_path(root, operation_id)
    _require_safe_destination(root, path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _write_atomic(path, canonical_json(record), mode=0o600)
    _fsync_directory(path.parent.parent)
    _fsync_directory(path.parent.parent.parent)
    _fsync_directory(path.parent.parent.parent.parent)
    return path


def remove_pending(path: Path) -> None:
    parent = path.parent
    path.unlink(missing_ok=True)
    if parent.is_dir():
        _fsync_directory(parent)


def pending_records(root: Path) -> list[Path]:
    directory = Path(root) / PENDING_REL
    if not directory.exists():
        return []
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("pending operation store is invalid")
    records = sorted(directory.glob("*.json"))
    if any(path.is_symlink() or not path.is_file() for path in records):
        raise ValueError("pending operation store contains an unsafe record")
    return records


@measure_write_step("history")
def write_operation_history(
    root: Path,
    operation_id: str,
    manifest: dict[str, Any],
    blobs: dict[str, bytes],
) -> list[str]:
    relative_root = HISTORY_REL / operation_id
    directory = Path(root) / relative_root
    _require_safe_destination(root, directory / "manifest.json")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    committed_paths: list[str] = []
    for relative, data in sorted(blobs.items()):
        member = PurePosixPath(relative)
        if member.is_absolute() or ".." in member.parts:
            raise ValueError("operation history path is invalid")
        target = Path(root) / relative_root.joinpath(*member.parts)
        _require_safe_destination(root, target)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        from .storage_history import link_existing_blob, remember_blob
        if target.exists() or not link_existing_blob(root, target, data):
            _write_immutable(target, data)
        remember_blob(root, target, sha256(data))
        committed_paths.append(target.relative_to(root).as_posix())
    manifest_path = directory / "manifest.json"
    _write_immutable(manifest_path, canonical_json(manifest))
    committed_paths.append(manifest_path.relative_to(root).as_posix())
    _fsync_directory(directory)
    _fsync_directory(directory.parent)
    _fsync_directory(directory.parent.parent)
    _fsync_directory(directory.parent.parent.parent)
    return committed_paths


def read_history_bytes(root: Path, relative: str, expected_hash: str) -> bytes:
    path = _safe_relative_path(root, relative)
    data = path.read_bytes()
    if sha256(data) != expected_hash:
        raise ValueError("operation history blob failed integrity check")
    return data


def read_manifest(root: Path, operation_id: str) -> dict[str, Any] | None:
    path = _safe_relative_path(root, (HISTORY_REL / operation_id / "manifest.json").as_posix())
    if not path.exists():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("operation manifest is invalid")
    if value.get("operation_id") != operation_id:
        raise ValueError("operation manifest identity is invalid")
    claimed_hash = str(value.get("manifest_sha256", ""))
    unhashed = dict(value)
    unhashed.pop("manifest_sha256", None)
    if claimed_hash != sha256(canonical_json(unhashed)):
        raise ValueError("operation manifest failed integrity check")
    return value


def remove_uncommitted_history(root: Path, operation_id: str, *, preserve: bool = False) -> None:
    target = _safe_relative_path(root, (HISTORY_REL / operation_id).as_posix())
    if target.is_symlink():
        raise ValueError("operation history path is invalid")
    if target.exists():
        if preserve:
            name = operation_id + "-" + uuid.uuid4().hex
            destination = _retention_path(root, PENDING_REL.parent / "interrupted", name)
            try:
                target.rename(destination)
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
                # raw/private is outside operation history and public backup selection.
                # If separately mounted too, retain the original and pending record.
                private = Path("raw/private/.interrupted-memory-operations")
                destination = _retention_path(root, private, name)
                target.rename(destination)
            _fsync_directory(destination.parent)
        else:
            shutil.rmtree(target)
        _fsync_directory(target.parent)


def _retention_path(root: Path, directory: Path, name: str) -> Path:
    destination = _safe_relative_path(root, (directory / name).as_posix())
    parent = destination.parent
    parent.parent.mkdir(mode=0o700, exist_ok=True)
    parent.mkdir(mode=0o700, exist_ok=True)
    info = parent.stat()
    if stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != os.geteuid():
        raise ValueError("interrupted operation storage must be private to its owner")
    for ancestor in parent.parents:
        _fsync_directory(ancestor)
        if ancestor == root:
            break
    return destination


def _safe_relative_path(root: Path, relative: str) -> Path:
    pure = PurePosixPath(relative)
    if pure.is_absolute() or not pure.parts or ".." in pure.parts or "\\" in relative:
        raise ValueError("operation history path is invalid")
    base = Path(root).resolve()
    target = base.joinpath(*pure.parts)
    current = base
    for part in pure.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("operation history path contains symlink")
    try:
        target.resolve(strict=False).relative_to(base)
    except ValueError as exc:
        raise ValueError("operation history path is outside vault") from exc
    return target


def _require_safe_destination(root: Path, target: Path) -> None:
    try:
        relative = target.relative_to(Path(root))
    except ValueError as exc:
        raise ValueError("operation record path is outside vault") from exc
    _safe_relative_path(root, relative.as_posix())


def _write_immutable(path: Path, data: bytes) -> None:
    if path.exists():
        if not path.is_file() or path.read_bytes() != data:
            raise FileExistsError("operation history already contains different bytes")
        return
    temporary = path.parent / ".preparing"
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, path)  # Publish complete bytes without replacing another file.
    finally:
        temporary.unlink(missing_ok=True)
    _fsync_directory(path.parent)


def _write_atomic(path: Path, data: bytes, *, mode: int) -> None:
    temporary = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
