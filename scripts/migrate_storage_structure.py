#!/usr/bin/env python3
"""Preview a storage migration, then apply the reviewed ID in recoverable batches."""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.backup_export import _directory, _fingerprint, _regular_file, _unchanged
from second_brain_mcp.frontmatter import parse_frontmatter
from second_brain_mcp.memory_operation_git import staged_paths, validate_repository
from second_brain_mcp.memory_operation_journal import canonical_json, pending_records, sha256
from second_brain_mcp.memory_operation_validation import (
    OperationRecoveryError, PreflightConflict, prepare_changes,
)
from second_brain_mcp.memory_operations import apply_operation
from second_brain_mcp.storage_migration import effective_settings, migration_path, plan_pages, storage_pages
from second_brain_mcp.temporal_selection import normalize_path_list
from second_brain_mcp.vault_updates import canonical_transaction_lock


class MigrationError(ValueError):
    """A public error code and any batch receipts already returned."""

    def __init__(self, code, operations=()):
        super().__init__(code)
        self.operations = list(operations)


def _unique_keys(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate setting")
    return data


def _inputs(root, config, config_path):
    if pending_records(root):
        raise MigrationError("pending_recovery")
    if config_path is not None:
        if config is not None:
            raise MigrationError("invalid_config")
        path = migration_path(config_path)
        with _directory(path.parent) as parent, _regular_file(parent, path.name) as handle:
            version = _fingerprint(os.fstat(handle.fileno()))
            config = json.load(handle, object_pairs_hook=_unique_keys)
            _unchanged(handle, parent, path.name, version)
    elif config is None:
        config = {}
    return effective_settings(config), storage_pages(root)


def migration_batches(changes):
    # Keep every replacement with its predecessors and each catalog with its parts.
    roots = {c.path: c.path for c in changes}

    def group_root(path):
        while roots[path] != path:
            path = roots[path]
        return path

    for change in changes:
        meta = parse_frontmatter(change.after.decode()) or {}
        linked = normalize_path_list(meta.get("supersedes"))
        if meta.get("storage_catalog_split") == "part":
            linked.append(meta.get("lineage_parent"))
        for path in linked:
            if path in roots:
                roots[group_root(path)] = group_root(change.path)
    groups = {}
    for change in changes:
        groups.setdefault(group_root(change.path), []).append(change)

    batches, current, size = [], [], 0
    for group in groups.values():
        amount = sum(len(c.after) for c in group)
        if amount > 900_000 or len(group) > 100:
            raise MigrationError("migration_group_too_large")
        if current and (size + amount > 900_000 or len(current) + len(group) > 100):
            batches.append(current)
            current, size = [], 0
        current.extend(group)
        size += amount
    if current:
        batches.append(current)
    return batches


def describe(batches):
    return [[{"path": c.path, "before_sha256": c.expected_sha256,
              "after_sha256": sha256(c.after)} for c in batch] for batch in batches]


def preview_identifier(settings, input_hashes, batches):
    return sha256(canonical_json({
        "schema": "storage-migration-preview-v1", "settings": settings,
        "inputs": input_hashes, "batches": describe(batches),
    }))


def _apply(root, batches, identifier, operations):
    validate_repository(root)
    if staged_paths(root).intersection(c.path for batch in batches for c in batch):
        raise MigrationError("path_already_staged")
    for number, batch in enumerate(batches, start=1):
        result = apply_operation(
            root, operation_id="storage-migration-" + uuid.uuid4().hex,
            kind="gardening", changes=batch, _lock_held=True,
            metadata={"reason": "owner-approved evidence-preserving storage migration",
                      "preview_id": identifier, "batch": number},
        )
        operations.append(result)
        if result["outcome"] != "applied":
            raise MigrationError("migration_conflict", operations)


def migrate(root, apply=False, *, config=None, config_path=None, preview_id=None):
    if apply and preview_id is None:
        raise MigrationError("preview_id_required")
    if not apply and preview_id is not None:
        raise MigrationError("apply_required")
    if apply and (not isinstance(preview_id, str) or not re.fullmatch("[a-f0-9]{64}", preview_id)):
        raise MigrationError("invalid_preview_id")

    operations = []
    try:
        root = migration_path(root)
        settings, pages = _inputs(root, config, config_path)
        changes, stats = plan_pages(pages, settings)
        batches = migration_batches(changes)
        hashes = {path: sha256(text.encode()) for path, text in pages.items()}
        identifier = preview_identifier(settings, hashes, batches)
        if apply and preview_id != identifier:
            raise MigrationError("stale_preview")

        # Reject stale approvals before creating locks, history, or other vault files.
        for batch in batches:
            prepare_changes(root, batch, operation_kind="gardening")
        if apply and batches:
            with canonical_transaction_lock(root):
                # Include pages that influenced the plan but are outside the write set.
                if _inputs(root, config, config_path) != (settings, pages):
                    raise MigrationError("stale_preview")
                _apply(root, batches, identifier, operations)
        return {**stats, "preview_id": identifier, "plan": describe(batches),
                "batches": len(batches), "applied": apply, "operations": operations}
    except MigrationError:
        raise
    except PreflightConflict as exc:
        raise MigrationError("migration_conflict", operations) from exc
    except OperationRecoveryError as exc:
        raise MigrationError("pending_recovery", operations) from exc
    except (ValueError, OSError, KeyError, TypeError, RuntimeError) as exc:
        raise MigrationError("migration_failed", operations) from exc


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # Argument values and exception strings can contain private material.
        raise MigrationError("invalid_arguments")


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--apply", action="store_true", help="Commit the reviewed preview")
    parser.add_argument("--preview-id", help="Required with --apply, copied from a prior preview")
    parser.add_argument("--config", type=Path, help="Private JSON with aliases and optional replacement policy")
    try:
        args = parser.parse_args()
        result = migrate(args.root, args.apply, config_path=args.config, preview_id=args.preview_id)
    except MigrationError as exc:
        print(json.dumps({"error": str(exc), "operations": exc.operations}))
        return 1
    except Exception:
        print(json.dumps({"error": "migration_failed"}))
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
