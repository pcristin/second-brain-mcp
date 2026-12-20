"""Bind validation, snapshots, commit events and refresh at the facade boundary."""
from .memory_commit import SaveEventContext
from .memory_update_service import MemoryUpdateContext, MemoryUpdateService
from .mutation_embedding_refresh import refresh_after_committed_mutation


def update_service(vault):
    return MemoryUpdateService(MemoryUpdateContext(
        root=vault.root, require_write=vault._require_write,
        read_snapshot=vault._wiki_source_read_lock, safe_path=vault._safe_path,
        clean_title=vault._clean_title, clean_content=vault._clean_content,
        clean_metadata=vault._clean_metadata_value, infer_page_type=vault._infer_page_type,
        after_commit=lambda: refresh_after_committed_mutation(vault),
        save_events=SaveEventContext(vault.root, vault.triage_config)))

def undo_memory_operation(
    self,
    *,
    operation_id: str,
    undo_id: str,
    reason: str,
) -> dict:
    return update_service(self).undo_memory_operation(operation_id=operation_id, undo_id=undo_id, reason=reason)

def update_memory(
    self,
    *,
    operation_id: str,
    previous_paths: list[str],
    expected_hashes: dict[str, str],
    title: str,
    content: str,
    reason: str,
    scope: str,
    effective_at: str,
    allow_cross_scope: bool = False,
    status: str | None = None,
    observed_at: str | None = None,
    additional_sources: list[str] | None = None,
) -> dict:
    return update_service(self).update_memory(
        operation_id=operation_id, previous_paths=previous_paths, expected_hashes=expected_hashes,
        title=title, content=content, reason=reason, scope=scope,
        status=status, observed_at=observed_at, additional_sources=additional_sources,
        effective_at=effective_at, allow_cross_scope=allow_cross_scope)

def _read_wiki_source_generation(self):
    return self.mutations.read_generation()

def _increment_wiki_source_generation(self):
    return self.mutations.increment_generation()

def _wiki_source_exclusive_lock(self):
    return self.mutations.source_exclusive()

def _recover_pending_memory_operations_under_lock(self):
    return self.mutations.recover_under_lock()

def _wiki_source_read_lock(self):
    return self.mutations.read_snapshot()

def _canonical_mutation_lock(self):
    return self.mutations.canonical_mutation()

def _mutation_lock(self):
    return self.mutations.mutation()


def thread_lock(self):
    return self.mutations.thread_lock


def set_thread_lock(self, value):
    self.mutations.thread_lock = value


def thread_local(self):
    return self.mutations.local
