"""Shared canonical source and mutation locks for vault update transactions."""

from __future__ import annotations

import contextlib
import fcntl
import os
from pathlib import Path
import threading
from typing import Iterator
import uuid


WIKI_SOURCE_LOCK_REL = Path(".second-brain-cache/wiki-source.lock")
WIKI_SOURCE_GENERATION_REL = Path(".second-brain-cache/wiki-source-generation")
VAULT_MUTATION_LOCK_REL = Path(".second-brain-cache/vault.lock")


@contextlib.contextmanager
def wiki_source_lock(root: Path, *, exclusive: bool) -> Iterator[None]:
    lock_path = Path(root) / WIKI_SOURCE_LOCK_REL
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="ascii") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def vault_mutation_file_lock(root: Path) -> Iterator[None]:
    lock_path = Path(root) / VAULT_MUTATION_LOCK_REL
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(descriptor, "a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def canonical_transaction_lock(root: Path) -> Iterator[None]:
    """Lock wiki source then root mutations without advancing its generation."""

    with wiki_source_lock(root, exclusive=True):
        with vault_mutation_file_lock(root):
            yield


def read_wiki_source_generation(root: Path) -> int:
    path = Path(root) / WIKI_SOURCE_GENERATION_REL
    try:
        raw = path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return 0
    try:
        generation = int(raw)
    except ValueError as exc:
        raise ValueError("wiki source generation is invalid") from exc
    if generation < 0:
        raise ValueError("wiki source generation is invalid")
    return generation


def ensure_wiki_source_generation(root: Path, target: int) -> int:
    """Advance monotonically to an already planned generation, idempotently."""

    current = read_wiki_source_generation(root)
    if target <= current:
        return current
    if target != current + 1:
        raise ValueError("wiki source generation changed during transaction")
    return _write_generation(root, target)


def increment_wiki_source_generation(root: Path) -> int:
    return _write_generation(root, read_wiki_source_generation(root) + 1)


def _write_generation(root: Path, generation: int) -> int:
    path = Path(root) / WIKI_SOURCE_GENERATION_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            handle.write(f"{generation}\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)
    return generation


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
