"""Own canonical/source lock nesting and mutation recovery, independent of Vault.

Canonical writes acquire source then mutation locks. Retrieval code must acquire
its request memo before the process mutation lock; read_index owns that order.
The lower-level transaction engine shares the same on-disk lock paths.
"""
from __future__ import annotations

from .recall_diagnostics import measure_write_step
import contextlib
import fcntl
from pathlib import Path
import threading

from .memory_operation_journal import pending_records
from .memory_operation_validation import OperationRecoveryError
from .vault_updates import (
    WIKI_SOURCE_LOCK_REL, VAULT_MUTATION_LOCK_REL,
    read_wiki_source_generation, increment_wiki_source_generation,
)


class MutationCoordinator:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.thread_lock = threading.RLock()
        self.local = threading.local()

    @contextlib.contextmanager
    def read_index(self, memo_lock=None):
        """Serialize index state under the established memo-before-mutation order."""
        with memo_lock if memo_lock is not None else contextlib.nullcontext():
            with self.thread_lock:
                yield

    @contextlib.contextmanager
    def borrow_canonical_transaction(self):
        """Reuse source/root locks already held by the recoverable engine.

        Only call inside the engine's change_factory callback, which owns both
        file locks. Restore the caller's nesting state even if regeneration fails.
        """
        missing = object()
        previous = {name: getattr(self.local, name, missing)
                    for name in ("canonical_depth", "depth")}
        self.local.canonical_depth = 1
        self.local.depth = 1
        try:
            yield
        finally:
            for name, value in previous.items():
                if value is missing:
                    delattr(self.local, name)
                else:
                    setattr(self.local, name, value)

    def ensure_recovered(self):
        if (
            getattr(self.local, "canonical_depth", 0)
            or getattr(self.local, "wiki_source_read_depth", 0)
            or getattr(self.local, "depth", 0)
        ):
            return []
        from .memory_operations import recover_operations

        return recover_operations(self.root)

    def read_generation(self) -> int:
        return read_wiki_source_generation(self.root)

    def increment_generation(self) -> int:
        return increment_wiki_source_generation(self.root)

    @contextlib.contextmanager
    def source_exclusive(self):
        depth = getattr(self.local, "wiki_source_exclusive_depth", 0)
        if depth:
            self.local.wiki_source_exclusive_depth = depth + 1
            try:
                yield
            finally:
                self.local.wiki_source_exclusive_depth = depth
            return

        lock_path = self.root / WIKI_SOURCE_LOCK_REL
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+", encoding="ascii") as handle:
            with measure_write_step("source_wait"):
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            self.local.wiki_source_exclusive_depth = 1
            try:
                with measure_write_step("source_held"):
                    yield
            finally:
                self.local.wiki_source_exclusive_depth = 0
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def recover_under_lock(self):
        if not pending_records(self.root):
            return []
        from .memory_operations import _recover_locked

        return _recover_locked(self.root)

    @contextlib.contextmanager
    def read_snapshot(self):
        if getattr(self.local, "canonical_depth", 0):
            yield self.read_generation()
            return
        if getattr(self.local, "wiki_source_exclusive_depth", 0):
            depth = getattr(self.local, "wiki_source_read_depth", 0)
            self.local.wiki_source_read_depth = depth + 1
            generation = self.read_generation()
            try:
                yield generation
            finally:
                self.local.wiki_source_read_depth = depth
            return
        depth = getattr(self.local, "wiki_source_read_depth", 0)
        if depth:
            self.local.wiki_source_read_depth = depth + 1
            try:
                yield self.local.wiki_source_generation
            finally:
                self.local.wiki_source_read_depth = depth
            return

        self.ensure_recovered()
        lock_path = self.root / WIKI_SOURCE_LOCK_REL
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            with lock_path.open("a+", encoding="ascii") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
                try:
                    pending = bool(pending_records(self.root))
                except BaseException:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    raise
                if pending:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                else:
                    self.local.wiki_source_read_depth = 1
                    try:
                        generation = self.read_generation()
                        self.local.wiki_source_generation = generation
                        yield generation
                    finally:
                        self.local.wiki_source_read_depth = 0
                        self.local.wiki_source_generation = None
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    return
            self.ensure_recovered()

    @contextlib.contextmanager
    def canonical_mutation(self):
        if getattr(self.local, "canonical_depth", 0):
            with self.mutation():
                yield
            return
        if getattr(self.local, "wiki_source_read_depth", 0):
            raise RuntimeError("cannot mutate canonical Markdown during a read snapshot")

        self.ensure_recovered()

        with self.source_exclusive():
            self.local.canonical_depth = 1
            try:
                with self.mutation():
                    self.recover_under_lock()
                    self.increment_generation()
                    yield
            finally:
                self.local.canonical_depth = 0

    @contextlib.contextmanager
    def mutation(self):
        local = self.local
        depth = getattr(local, "depth", 0)
        if depth:
            local.depth = depth + 1
            try:
                yield
            finally:
                local.depth = depth
            return

        canonical_source_held = bool(getattr(local, "canonical_depth", 0))
        read_snapshot_held = bool(getattr(local, "wiki_source_read_depth", 0))
        if not canonical_source_held and not read_snapshot_held:
            self.ensure_recovered()

        while True:
            retry_recovery = False
            with self.thread_lock:
                lock_path = self.root / VAULT_MUTATION_LOCK_REL
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                with lock_path.open("w", encoding="utf-8") as handle:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                    local.depth = 1
                    try:
                        if canonical_source_held:
                            self.recover_under_lock()
                        retry_recovery = bool(pending_records(self.root))
                    except BaseException:
                        local.depth = 0
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                        raise
                    if retry_recovery:
                        local.depth = 0
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    else:
                        try:
                            yield
                        finally:
                            local.depth = 0
                            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                        return
            if read_snapshot_held:
                raise OperationRecoveryError(
                    "pending memory operations need recovery before mutation"
                )
            self.ensure_recovered()
