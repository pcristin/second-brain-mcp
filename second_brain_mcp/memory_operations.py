"""Content-bound, recoverable transactions for canonical wiki pages."""

from __future__ import annotations

from contextlib import ExitStack, nullcontext
from dataclasses import dataclass
import os
from pathlib import Path
import stat
import uuid
from typing import Any, Callable

from .memory_operation_git import (
    GitOperationError,
    advance_operation_index,
    commit_exact_paths,
    current_head,
    find_operation_commit,
    staged_paths,
    reconcile_operation_index,
    validate_repository,
)
from .memory_operation_journal import (
    HISTORY_REL,
    PENDING_REL,
    load_pending,
    pending_records,
    read_history_bytes,
    read_manifest,
    remove_pending,
    remove_uncommitted_history,
    sha256,
    write_operation_history,
    write_pending,
)
from .memory_operation_validation import (
    OperationRecoveryError,
    PreflightConflict,
    archive_created_page,
    build_manifest,
    existing_operation_request_matches,
    prepare_changes,
    safe_metadata,
    validate_operation_id,
    validate_operation_kind,
    verify_pending_record,
)
from .vault_updates import (
    canonical_transaction_lock,
    wiki_source_lock,
    ensure_wiki_source_generation,
    read_wiki_source_generation,
)


@dataclass(frozen=True)
class FileChange:
    path: str
    expected_sha256: str | None
    after: bytes


def _fault_point(name: str) -> None:
    """Fault-injection seam used by deterministic recovery tests."""


def apply_operation(
    root: Path,
    *,
    operation_id: str,
    kind: str,
    changes: list[FileChange],
    metadata: dict[str, Any],
    change_factory: Callable[[], list[FileChange]] | None = None,
    save_event_vault: Any | None = None,
    mutation_guard: Any | None = None,
    _lock_held: bool = False,
    _capture_plan=None,
    _replay_only: bool = False,
) -> dict[str, Any]:
    root = Path(root).resolve()
    validate_operation_id(operation_id)
    validate_operation_kind(kind)
    if change_factory is not None and (
        kind not in {"gardening", "project", "triage"} or not isinstance(changes, list) or changes
    ):
        raise ValueError("deferred changes are reserved for empty supported operations")
    safe_meta = safe_metadata(metadata)
    if not _lock_held:
        recover_operations(root)
    with (nullcontext() if _lock_held else canonical_transaction_lock(root)), ExitStack() as guards:
        if mutation_guard is not None:guards.enter_context(mutation_guard())
        _recover_locked(root)
        validate_repository(root)
        if kind == "update":
            from .project_writes import check_locked
            check_locked(root)
        if change_factory is not None:
            replay = _existing_deferred_operation_result(
                root, operation_id, kind, safe_meta
            )
            if replay is not None:
                return replay
            try:
                changes = change_factory()
            except PreflightConflict as conflict:
                return _conflict(operation_id, [conflict.path], conflict.reason)
            if not isinstance(changes, list) or not changes:
                raise ValueError("deferred operation requires one or more changes")
        existing = _existing_operation_result(root, operation_id, kind, changes, safe_meta)
        if existing is not None:
            return existing
        if _replay_only:
            # A manifest seen before taking the lock must still be present.
            return _conflict(operation_id, [item.path for item in changes], "operation_commit_missing")
        try:
            prepared = prepare_changes(root, changes, operation_kind=kind,
                                       validated_capture_pages=_capture_plan.validated_pages if _capture_plan else None)
        except PreflightConflict as conflict:
            return _conflict(operation_id, [conflict.path], conflict.reason)
        if not prepared:
            raise ValueError("operation requires at least one changed path")
        conflicting = sorted(set(item["path"] for item in prepared) & staged_paths(root))
        if conflicting:
            return _conflict(operation_id, conflicting, "path_already_staged")

        manifest, manifest_hash, blobs = build_manifest(
            operation_id, kind, prepared, safe_meta, effective_at=_capture_plan.effective_at if _capture_plan else None
        )

        expected_head = current_head(root)
        if _capture_plan and (_capture_plan.base != expected_head or _capture_plan.manifest_hash != manifest_hash):
            _capture_plan = None
        source_generation = read_wiki_source_generation(root)
        record = {
            "schema_version": 1,
            "operation_id": operation_id,
            "kind": kind,
            "manifest_sha256": manifest_hash,
            "expected_head": expected_head,
            "source_generation_before": source_generation,
            "source_generation_target": source_generation + 1,
            "changes": manifest["changes"],
            "history_paths": [
                *((HISTORY_REL / operation_id / name).as_posix() for name in sorted(blobs)),
                (HISTORY_REL / operation_id / "manifest.json").as_posix(),
            ],
        }
        pending_path = write_pending(root, operation_id, record)
        try:
            committed_paths = write_operation_history(root, operation_id, manifest, blobs)
            if committed_paths != record["history_paths"]:
                raise OperationRecoveryError("operation history paths changed during preparation")
            _fault_point("after_prepared")
            for item in prepared:
                _atomic_replace(root / item["path"], item["after"])
                _fault_point(f"after_replace:{item['path']}")

            triage_intents = []
            if save_event_vault is not None:
                from .triage_save_events import stage_saved_inputs
                try:
                    triage_intents = stage_saved_inputs(save_event_vault, [item['path'] for item in prepared], baseline_rev=expected_head)
                except Exception:
                    triage_intents = [{'stage_error': True}]
            all_paths = [item["path"] for item in prepared] + record["history_paths"]
            commit = commit_exact_paths(
                root,
                all_paths,
                expected_head=expected_head,
                operation_id=operation_id,
                manifest_hash=manifest_hash,
                kind=kind,
                fault_point=_fault_point, **({"capture_plan": _capture_plan} if _capture_plan else {}),
            )
            _fault_point("after_ref_update")
            image = None
            if _capture_plan:
                from .memory_operation_git import _git_text
                from .prepared_capture_git import git_config_digest
                if (git_config_digest(root) == _capture_plan.config_digest and
                        _git_text(root, "rev-parse", commit + "^{tree}").strip() == _capture_plan.root_tree):
                    image = _capture_plan.index
            if not advance_operation_index(root, expected_head, commit,
                                           paths=all_paths if kind in {"capture", "triage"} else None, fault_point=_fault_point,
                                           **({"image": image} if image else {})):
                raise OperationRecoveryError("committed operation has a staged-path conflict")
            ensure_wiki_source_generation(root, source_generation + 1)
            remove_pending(pending_path)
            result = _result(operation_id, "applied", prepared, commit)
            if save_event_vault is not None and save_event_vault.triage_config.enabled:
                from .triage_save_events import activate_saved_inputs
                try:
                    result['classification'] = activate_saved_inputs(save_event_vault, triage_intents, {'committed': True, 'rev': commit})
                except Exception:
                    result['classification'] = {'status': 'unavailable', 'reason': 'queue_unavailable'}
            return result
        except BaseException as exc:
            if not isinstance(exc, Exception):
                raise
            commit = find_operation_commit(
                root,
                operation_id=operation_id,
                manifest_hash=manifest_hash,
                changes=manifest["changes"],
                manifest_path=(HISTORY_REL / operation_id / "manifest.json").as_posix(),
            )
            if commit and _is_ancestor(root, commit, current_head(root)):
                _complete_committed(root, record, commit)
                return _result(operation_id, "applied", prepared, commit)
            try:
                preserve = verify_pending_record(root, record)
                _rollback_precommit(root, record, recovery=False)
                remove_uncommitted_history(root, operation_id, preserve=preserve)
                remove_pending(pending_path)
            except OperationRecoveryError:
                raise
            except Exception as rollback_error:
                raise OperationRecoveryError("operation rollback needs recovery") from rollback_error
            reason = "git_compare_and_swap_failed" if isinstance(exc, GitOperationError) else "operation_write_failed"
            return _conflict(operation_id, [item["path"] for item in prepared], reason)


def undo_operation(
    root: Path,
    *,
    operation_id: str,
    undo_id: str,
    reason: str,
    save_event_vault: Any | None = None,
    mutation_guard: Any | None = None,
) -> dict[str, Any]:
    root = Path(root).resolve()
    validate_operation_id(operation_id)
    validate_operation_id(undo_id)
    recover_operations(root)
    prior_undo = read_manifest(root, undo_id)
    if prior_undo is not None:
        prior_changes = [
            FileChange(
                str(entry["path"]),
                str(entry["before_sha256"]) if entry["before_exists"] else None,
                read_history_bytes(root, entry["after_blob"], entry["after_sha256"]),
            )
            for entry in prior_undo.get("changes", [])
        ]
        repeated = _existing_operation_result(
            root,
            undo_id,
            "undo",
            prior_changes,
            safe_metadata({"reason": reason, "undo_of": operation_id}),
        )
        if repeated is not None:
            return repeated
    manifest = read_manifest(root, operation_id)
    if manifest is None:
        return _conflict(undo_id, [], "operation_not_found")
    changes: list[FileChange] = []
    for entry in manifest.get("changes", []):
        path = str(entry["path"])
        target = root / path
        current = target.read_bytes() if target.is_file() else None
        if current is None or sha256(current) != entry["after_sha256"]:
            return _conflict(undo_id, [path], "postimage_changed")
        if entry["before_exists"]:
            before = read_history_bytes(root, entry["before_blob"], entry["before_sha256"])
        elif path == "reviews/resolved.md":
            before = b"# Resolved Reviews\n"
        else:
            before = archive_created_page(current, operation_id)
        changes.append(FileChange(path, sha256(current), before))
    return apply_operation(
        root,
        operation_id=undo_id,
        save_event_vault=save_event_vault,
        kind="undo",
        changes=changes,
        metadata={"reason": reason, "undo_of": operation_id},
    )


def recover_operations(root: Path) -> list[dict[str, Any]]:
    root = Path(root).resolve()
    if not pending_records(root):
        return []
    # Normal readers can encounter a live writer after its journal is durable.
    # Share admission after that writer exits. Only an orphan needs recovery
    # under both exclusive locks. Recheck after acquiring those locks as usual.
    with wiki_source_lock(root, exclusive=False):
        if not pending_records(root):
            return []
    with canonical_transaction_lock(root):
        return _recover_locked(root)


def _recover_locked(root: Path) -> list[dict[str, Any]]:
    recovered = []
    for path in pending_records(root):
        try:
            record = load_pending(path)
        except Exception as exc:
            raise OperationRecoveryError("pending memory operation record is invalid") from exc
        operation_id = str(record.get("operation_id", ""))
        try:
            validate_operation_id(operation_id)
            if path.name != f"{operation_id}.json":
                raise OperationRecoveryError("pending operation identity is invalid")
            preserve = verify_pending_record(root, record)
            changes = record["changes"]
            manifest_hash = str(record["manifest_sha256"])
            manifest_path = (HISTORY_REL / operation_id / "manifest.json").as_posix()
            commit = find_operation_commit(
                root,
                operation_id=operation_id,
                manifest_hash=manifest_hash,
                changes=changes,
                manifest_path=manifest_path,
            )
            if commit and _is_ancestor(root, commit, current_head(root)):
                _complete_committed(root, record, commit)
                recovered.append(_result(operation_id, "already_applied", changes, commit))
            else:
                changed = _rollback_precommit(root, record, recovery=True)
                if changed:
                    ensure_wiki_source_generation(root, int(record["source_generation_target"]))
                remove_uncommitted_history(root, operation_id, preserve=preserve)
                remove_pending(path)
                recovered.append(_result(operation_id, "conflict", changes, None, "prepared_operation_rolled_back"))
        except OperationRecoveryError:
            raise
        except Exception as exc:
            raise OperationRecoveryError("pending memory operation needs manual resolution") from exc
    return recovered


def _complete_committed(root: Path, record: dict[str, Any], commit: str) -> None:
    operation_id = str(record["operation_id"])
    manifest = read_manifest(root, operation_id)
    if manifest is None or manifest.get("manifest_sha256") != record.get("manifest_sha256"):
        raise OperationRecoveryError("committed operation history is missing or invalid")
    changes = record["changes"]
    for change in changes:
        path = root / change["path"]
        if not path.is_file() or sha256(path.read_bytes()) != change["after_sha256"]:
            raise OperationRecoveryError("committed operation postimage conflicts with working tree")
    paths = [change["path"] for change in changes] + list(record.get("history_paths", []))
    if not reconcile_operation_index(root, str(record["expected_head"]), commit, paths):
        raise OperationRecoveryError("committed operation has a staged-path conflict")
    ensure_wiki_source_generation(root, int(record["source_generation_target"]))
    remove_pending(Path(root) / PENDING_REL / f"{operation_id}.json")


def _rollback_precommit(root: Path, record: dict[str, Any], *, recovery: bool) -> bool:
    changed = False
    to_restore: list[tuple[Path, bytes | None]] = []
    for item in record["changes"]:
        path = root / item["path"]
        current = path.read_bytes() if path.is_file() else None
        current_hash = sha256(current) if current is not None else None
        if current_hash == item["after_sha256"]:
            before = (
                read_history_bytes(root, item["before_blob"], item["before_sha256"])
                if item["before_exists"]
                else None
            )
            to_restore.append((path, before))
        elif current_hash != (item.get("before_sha256") if item.get("before_exists") else None):
            raise OperationRecoveryError("precommit operation conflicts with an external edit")
    for path, before in to_restore:
        if before is None:
            path.unlink(missing_ok=True)
            _fsync_directory(path.parent)
        else:
            _atomic_replace(path, before)
        changed = True
    return changed


def _existing_operation_result(
    root: Path,
    operation_id: str,
    kind: str,
    changes: list[FileChange],
    metadata: dict[str, Any],
) -> dict[str, Any] | None:
    manifest = read_manifest(root, operation_id)
    if manifest is None:
        return None
    matches, paths = existing_operation_request_matches(root, manifest, kind, changes, metadata)
    if not matches:
        return _conflict(operation_id, paths, "operation_id_reused")
    for item in manifest["changes"]:
        current = root / item["path"]
        if not current.is_file() or sha256(current.read_bytes()) != item["after_sha256"]:
            return _conflict(operation_id, [item["path"]], "postimage_changed")
    manifest_hash = str(manifest.get("manifest_sha256", ""))
    commit = find_operation_commit(
        root,
        operation_id=operation_id,
        manifest_hash=manifest_hash,
        changes=manifest["changes"],
        manifest_path=(HISTORY_REL / operation_id / "manifest.json").as_posix(),
    )
    if commit is None or not _is_ancestor(root, commit, current_head(root)):
        return _conflict(operation_id, [item["path"] for item in manifest["changes"]], "operation_commit_missing")
    return _result(operation_id, "already_applied", manifest["changes"], commit)


def _existing_deferred_operation_result(
    root: Path,
    operation_id: str,
    kind: str,
    metadata: dict[str, Any],
) -> dict[str, Any] | None:
    manifest = read_manifest(root, operation_id)
    if manifest is None:
        return None
    if manifest.get("kind") != kind or manifest.get("metadata", {}) != metadata:
        return _conflict(operation_id, [], "operation_id_reused")
    changes = []
    for item in manifest.get("changes", []):
        before_hash = item.get("before_sha256", "") if item.get("before_exists") else None
        changes.append(
            FileChange(
                str(item["path"]),
                str(before_hash) if before_hash else None,
                read_history_bytes(root, item["after_blob"], item["after_sha256"]),
            )
        )
    return _existing_operation_result(root, operation_id, kind, changes, metadata)


def _atomic_replace(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    from .memory_operation_git import is_ancestor
    return is_ancestor(root, ancestor, descendant)


def _conflict(operation_id: str, paths: list[str], reason: str) -> dict[str, Any]:
    return {
        "operation_id": operation_id,
        "outcome": "conflict",
        "changed_paths": [],
        "commit": None,
        "conflicts": [{"path": path, "reason": reason} for path in paths] or [{"path": "", "reason": reason}],
    }


def _result(
    operation_id: str,
    outcome: str,
    changes: list[Any],
    commit: str | None,
    reason: str = "",
) -> dict[str, Any]:
    paths = [item["path"] if isinstance(item, dict) else item["path"] for item in changes]
    return {
        "operation_id": operation_id,
        "outcome": outcome,
        "changed_paths": paths if outcome == "applied" else [],
        "commit": commit,
        "conflicts": ([{"path": path, "reason": reason} for path in paths] if reason else []),
    }


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
