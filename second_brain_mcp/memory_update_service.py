"""Content-bound update and undo orchestration, independent of Vault.

Read predecessors under a shared snapshot, then release it before the engine
acquires its source/mutation locks and rechecks hashes. The engine alone owns
journaling, rollback, exact Git commit and generation publication. Do not wrap
its calls in another canonical file lock. Post-commit work follows lock release.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from pathlib import Path
from typing import Any, Callable, ContextManager

from .frontmatter import parse_frontmatter, yaml_scalar
from . import project_writes
from .memory_commit import SaveEventContext
from .memory_paths import infer_page_type, slugify
from .memory_update_render import (
    _replacement_path, _update_intent_sha256, _replay_existing_update,
    _render_replacement_page, _update_predecessor_frontmatter, _unique_paths,
    _inherited_metadata,
)
from .temporal_selection import (
    frontmatter_path_list, normalize_temporal_timestamp, parse_temporal_timestamp,
)
from .trust_policy import TrustZone, trust_zone_for_path
from .update_progress import apply_progress, progress_fields


class ProtectedPredecessorError(ValueError):
    """A verified predecessor is protected against replacement."""


class StalePredecessorError(ValueError):
    """The page bytes differ from the caller's snapshot."""


@dataclass(frozen=True)
class MemoryUpdateContext:
    root: Path
    require_write: Callable[[], None]
    read_snapshot: Callable[[], ContextManager[int]]
    safe_path: Callable[..., Path]
    clean_title: Callable[[str], str]
    clean_content: Callable[[str], str]
    clean_metadata: Callable[[Any, str], str]
    after_commit: Callable[[], None]
    save_events: SaveEventContext
    infer_page_type: Callable[[str], str] = infer_page_type


@dataclass(frozen=True)
class MemoryUpdateService:
    context: MemoryUpdateContext

    def undo_memory_operation(
        self,
        *,
        operation_id: str,
        undo_id: str,
        reason: str,
    ) -> dict:
        """Delegate a guarded undo to the shared operation service."""
        self.context.require_write()
        from .memory_operations import undo_operation

        result = undo_operation(
            self.context.root,
            operation_id=operation_id,
            undo_id=undo_id,
            reason=reason,
            save_event_vault=self.context.save_events,
        )
        if result.get("outcome") in {"applied", "already_applied"}:
            self.context.after_commit()
        return result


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
        from .memory_operation_validation import validate_canonical_path, validate_operation_id
        from .memory_operation_journal import read_history_bytes, read_manifest
        from .memory_operations import FileChange, apply_operation

        self.context.require_write()
        validate_operation_id(operation_id)
        cleaned_title = self.context.clean_title(title)
        cleaned_content = self.context.clean_content(content)
        cleaned_reason = self.context.clean_metadata(reason, "reason")
        cleaned_scope = self.context.clean_metadata(scope, "scope")
        if not isinstance(allow_cross_scope, bool):
            raise ValueError("allow_cross_scope must be a boolean")
        effective = normalize_temporal_timestamp(effective_at, field="effective_at")
        effective_time = parse_temporal_timestamp(effective, field="effective_at")
        assert effective_time is not None
        if not isinstance(previous_paths, list):
            raise ValueError("previous_paths must be a list")
        if any(not isinstance(path, str) or not path for path in previous_paths):
            raise ValueError("previous_paths must contain nonempty paths")
        paths = list(dict.fromkeys(previous_paths))
        if not paths:
            raise ValueError("one or more previous paths are required")
        if not isinstance(expected_hashes, dict) or set(expected_hashes) != set(paths):
            raise ValueError("expected_hashes must exactly match previous_paths")

        first_path = validate_canonical_path(self.context.root, paths[0])
        new_path = _replacement_path(first_path, effective, cleaned_title, operation_id)
        if new_path in paths:
            raise ValueError("replacement cannot supersede itself")
        progress = progress_fields(status, observed_at, additional_sources)
        intent = dict(
            progress=progress,
            operation_id=operation_id,
            previous_paths=paths,
            expected_hashes=expected_hashes,
            title=cleaned_title,
            content=cleaned_content,
            reason=cleaned_reason,
            scope=cleaned_scope,
            effective_at=effective,
            allow_cross_scope=allow_cross_scope,
        )
        binding = project_writes.current()
        intent_sha256 = _update_intent_sha256(**intent, approved_project_id=binding.project_id if binding else "")
        replay = _replay_existing_update(
            self.context.root,
            operation_id=operation_id,
            previous_paths=paths,
            expected_hashes=expected_hashes,
            new_path=new_path,
            legacy_path=(Path(first_path).parent /
                         f"{effective[:10]}-{slugify(cleaned_title)}-{operation_id[:12]}.md").as_posix(),
            intent_sha256=intent_sha256,
            legacy_intent_sha256=_update_intent_sha256(**intent) if binding else None,
            read_manifest=read_manifest,
            read_history_bytes=read_history_bytes,
            FileChange=FileChange,
            apply_operation=apply_operation,
        )
        if replay is not None:
            if replay.get("outcome") in {"applied", "already_applied"}:
                self.context.after_commit()
            return replay

        predecessors: list[dict[str, object]] = []
        expected_changes: list[FileChange] = []
        with self.context.read_snapshot():
            for rel_path in paths:
                canonical = validate_canonical_path(self.context.root, rel_path)
                page = self.context.safe_path(canonical)
                before = page.read_bytes()
                digest = hashlib.sha256(before).hexdigest()
                expected = expected_hashes.get(canonical)
                if not isinstance(expected, str) or expected != digest:
                    raise StalePredecessorError(f"expected hash mismatch for {canonical}")
                text = before.decode("utf-8")
                metadata = parse_frontmatter(text) or {}
                zone = trust_zone_for_path(canonical, metadata)
                if (zone == TrustZone.PROTECTED
                        or metadata.get("trust_zone", "").strip().casefold() == "protected"
                        or metadata.get("type", "").strip().casefold() in {"goal", "person"}):
                    raise ProtectedPredecessorError(
                        "only canonical or reviewed wiki locations, not protected pages, may be predecessors"
                    )
                predecessor_scope = str(metadata.get("scope") or "global")
                if not allow_cross_scope and predecessor_scope != cleaned_scope:
                    raise ValueError("predecessor scope does not match destination scope")
                start = parse_temporal_timestamp(
                    metadata.get("valid_from") or metadata.get("created"),
                    field="valid_from",
                )
                old_end = parse_temporal_timestamp(
                    metadata.get("valid_until"),
                    field="valid_until",
                )
                if start is not None and effective_time < start:
                    raise ValueError("effective_at precedes a predecessor's valid_from")
                if old_end is not None and effective_time >= old_end:
                    raise ValueError("effective_at must precede predecessor valid_until")
                replacement_end = effective_time
                predecessors.append(
                    {
                        "path": canonical,
                        "before": before,
                        "metadata": metadata,
                        "inherited": _inherited_metadata(text),
                        "old_end": old_end,
                        "scope": predecessor_scope,
                        "text": text,
                        "valid_until": normalize_temporal_timestamp(
                            replacement_end,
                            field="valid_until",
                        ),
                        "superseded_by": frontmatter_path_list(text, "superseded_by"),
                    }
                )

        if any(
            new_path in frontmatter_path_list(str(item["text"]), "supersedes")
            for item in predecessors
        ):
            raise ValueError("replacement would create a supersession cycle")
        validate_canonical_path(self.context.root, new_path)
        if (self.context.root / new_path).exists():
            raise ValueError("replacement path already exists")

        inherited = predecessors[0]["inherited"]
        if any(item["inherited"] != inherited for item in predecessors[1:]):
            raise ValueError("predecessor metadata differs; update separately without merging attribution")
        if progress:
            inherited = apply_progress(predecessors, cleaned_scope, progress)
        if binding := project_writes.current():
            inherited = dict(inherited)
            key = "project_memberships_json"
            inherited.setdefault(key, f"{key}: {yaml_scalar(project_writes.membership_json(binding.project_id))}")
        ends = [item["old_end"] for item in predecessors if item["old_end"] is not None]
        successor_end = normalize_temporal_timestamp(min(ends), field="valid_until") if ends else ""
        today = datetime.now(timezone.utc).date().isoformat()
        new_text = _render_replacement_page(
            title=cleaned_title,
            inherited=inherited,
            valid_until=successor_end,
            scope=cleaned_scope,
            effective_at=effective,
            previous_paths=paths,
            content=cleaned_content,
            created=today,
        )

        for item in predecessors:
            old_path = str(item["path"])
            updated = _update_predecessor_frontmatter(
                str(item["text"]),
                valid_until=str(item["valid_until"]),
                superseded_by=_unique_paths([*item["superseded_by"], new_path]),
            )
            expected_changes.append(
                FileChange(
                    old_path,
                    hashlib.sha256(bytes(item["before"])).hexdigest(),
                    updated.encode("utf-8"),
                )
            )
        expected_changes.append(FileChange(new_path, None, new_text.encode("utf-8")))
        result = apply_operation(
            self.context.root,
            operation_id=operation_id,
            save_event_vault=self.context.save_events,
            kind="update",
            changes=expected_changes,
            metadata={
                "reason": cleaned_reason,
                "scope": cleaned_scope,
                "source_scopes": [item["scope"] for item in predecessors],
                "effective_at": effective,
                "allow_cross_scope": bool(allow_cross_scope),
                "intent_version": 2,
                "intent_sha256": intent_sha256,
            },
        )
        if result.get("outcome") in {"applied", "already_applied"}:
            self.context.after_commit()
        return {**result, "path": new_path, "previous_paths": paths}
