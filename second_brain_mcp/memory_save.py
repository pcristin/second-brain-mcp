"""Canonical save and legacy append paths; preserve caller-owned lock boundaries."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from .capture_write_intent import capture_preparation
from .capture_contexts import MemorySaveContext, MemoryAppendContext
import re
from datetime import datetime, timezone
from .memory_capture import PAGE_TYPES, CONFIDENCE_LEVELS, STATUSES
from .capture_service import PRIVACY_LEVELS
from .trust_policy import trust_zone_for_path, validate_trust_override, retention_for_memory
from .triage_save_events import duplicate_classification, with_classification
from .metrics import record_metric
from . import project_writes


@dataclass(frozen=True)
class MemorySaveService:
    context: MemorySaveContext

    def save_memory(
        self,
        title: str,
        content: str,
        page_type: str = "query",
        privacy: str = "personal",
        status: str = "active",
        confidence: str = "medium",
        review_required: bool = False,
        sources: list[str] | None = None,
        speaker: str = "user",
        speaker_role: str = "owner",
        scope: str = "global",
        observed_at: str = "",
        valid_from: str = "",
        valid_until: str = "",
        trust_zone: str = "",
        retention: str = "",
        lineage_parent: str = "",
        source_uri: str = "",
        force_unique: bool = False,
        _defer_commit: bool = False,
        _preserve_unknown_observed_at: bool = False,
    ) -> dict[str, Any]:
        standalone = not _defer_commit and self.context.prepare_snapshot is not None
        with capture_preparation(self.context.root, standalone) as publishing:
            self.context.require_write()
            title = self.context.clean_title(title)
            content = self.context.clean_content(content)
            page_type = self.context.validate_enum(page_type, PAGE_TYPES, "page_type")
            privacy = self.context.validate_enum(privacy, PRIVACY_LEVELS, "privacy")
            status = self.context.validate_enum(status, STATUSES, "status")
            confidence = self.context.validate_enum(confidence, CONFIDENCE_LEVELS, "confidence")
            source_list = self.context.clean_sources(sources or [])
            provenance = {
                "speaker": self.context.clean_metadata(speaker, "speaker"),
                "speaker_role": self.context.clean_metadata(
                    speaker_role,
                    "speaker_role",
                ),
                "scope": self.context.clean_metadata(scope, "scope"),
                "observed_at": self.context.clean_metadata(
                    observed_at,
                    "observed_at",
                    allow_empty=True,
                ),
                "valid_from": self.context.clean_metadata(
                    valid_from,
                    "valid_from",
                    allow_empty=True,
                ),
                "valid_until": self.context.clean_metadata(
                    valid_until,
                    "valid_until",
                    allow_empty=True,
                ),
                "lineage_parent": self.context.clean_metadata(
                    lineage_parent,
                    "lineage_parent",
                    allow_empty=True,
                ),
                "source_uri": self.context.clean_metadata(
                    source_uri,
                    "source_uri",
                    allow_empty=True,
                ),
            }
            default_zone = trust_zone_for_path(
                f"wiki/{PAGE_TYPES[page_type]}",
                {"type": page_type},
            )
            selected_zone = (
                validate_trust_override(
                    requested=trust_zone,
                    source_zone=default_zone,
                    caller_authoritative=True,
                )
                if trust_zone
                else default_zone
            )
            retention_value = str(retention or "").strip().casefold()
            if binding := project_writes.current():
                provenance["project_memberships_json"] = project_writes.membership_json(binding.project_id)
                if provenance["scope"] == "global":
                    provenance["scope"] = self.context.clean_metadata(binding.scope, "scope")
            if retention_value and not (
                retention_value in {"permanent", "standard", "ephemeral"}
                or re.fullmatch(r"\d+d", retention_value)
            ):
                raise ValueError("retention must be permanent, standard, ephemeral, or Nd")
            if not retention_value:
                retention_value = retention_for_memory({"type": page_type})

            if not _defer_commit and self.context.warm_save_catalog and (self.context.root / '.git').exists():
                try:
                    self.context.warm_save_catalog()
                except Exception:
                    # Triage is optional. Stage reports actual catalog failures in its receipt.
                    pass
            today = datetime.now(timezone.utc).date().isoformat()
            slug = self.context.slugify(title)
            target_dir = self.context.root / "wiki" / PAGE_TYPES[page_type]
            requested = target_dir / f"{today}-{slug}.md"
            observed_value = provenance["observed_at"]
            if not observed_value and not _preserve_unknown_observed_at:
                observed_value = datetime.now(timezone.utc).isoformat()

            source_yaml = "[]" if not source_list else "\n" + "\n".join(f"  - {self.context.yaml_scalar(source)}" for source in source_list)
            provenance_yaml = "".join(
                f"{key}: {self.context.yaml_scalar(value)}\n"
                for key, value in {
                    **provenance,
                    "observed_at": observed_value,
                    "trust_zone": selected_zone.value,
                    "retention": retention_value,
                    # Preserve existing owner checklists while keeping every new goal opt-in.
                    "task_tracking": "explicit" if page_type == "goal" else "",
                }.items()
                if value
            )
            page = (
                "---\n"
                f"title: {self.context.yaml_scalar(title)}\n"
                f"type: {self.context.yaml_scalar(page_type)}\n"
                f"status: {self.context.yaml_scalar(status)}\n"
                f"privacy: {self.context.yaml_scalar(privacy)}\n"
                f"created: {today}\n"
                f"updated: {today}\n"
                f"sources: {source_yaml}\n"
                f"confidence: {self.context.yaml_scalar(confidence)}\n"
                f"review_required: {str(bool(review_required)).lower()}\n"
                f"{provenance_yaml}"
                "---\n\n"
                f"# {title}\n\n"
                "Related: [[Wiki Index]]\n\n"
                f"{content.rstrip()}\n"
            )
            candidate = None
            if not _defer_commit and self.context.prepare_snapshot:
                from .capture_persistence import prepare_capture
                candidate = prepare_capture(self.context.persistence, requested, page, page_type, title,
                                            self.context.prepare_snapshot)
            publishing()
            with self.context.canonical_mutation():
                project_writes.check_locked(self.context.root)
                target_dir.mkdir(parents=True, exist_ok=True)
                from .capture_persistence import matching_page, persist_capture, duplicate_receipt
                match = None if force_unique else matching_page(requested, page, explicit_observed_at=bool(provenance['observed_at']))
                if match is not None:
                    rel = match.relative_to(self.context.root).as_posix()
                    # Repair legacy interrupted writes before acknowledging a duplicate.
                    commit = duplicate_receipt(self.context.persistence, rel)
                    return duplicate_classification(self.context.persistence.save_events, {"path":rel, "duplicate_of":rel, "commit":commit})
                target = self.context.available_path(requested)
                rel = target.relative_to(self.context.root).as_posix()
                if not _defer_commit and (self.context.root / '.git').exists():
                    commit = persist_capture(self.context.persistence, target, page, page_type, title, **({"candidate": candidate} if candidate else {}))
                else:
                    target.write_text(page, encoding="utf-8")
                    index_paths = self.context.update_indexes(page_type, title, rel)
                    log_rel = self.context.append_log("memory", title, [rel, *index_paths])
                    changed_paths = [rel, *index_paths, log_rel]
                    if _defer_commit:
                        return {"path": rel, "commit": {}, "embedding_refresh": None,
                                "_changed_paths": changed_paths}
                    commit = self.context.commit(changed_paths, f"memory: add {slug}")

        record_metric(self.context.root, "write", tool="save_memory", ok=True,
                      page_type=page_type, committed=bool(commit.get("committed")))
        return with_classification({"path": rel, "commit": commit,
                                    "embedding_refresh": self.context.refresh_embeddings()})


@dataclass(frozen=True)
class MemoryAppendService:
    context: MemoryAppendContext

    def append_memory_update(
        self,
        rel_path: str,
        title: str,
        content: str,
        confidence: str,
        review_required: bool,
    ) -> dict[str, Any]:
        target = self.context.safe_path(rel_path)
        existing = target.read_text(encoding="utf-8", errors="replace")
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        updated = existing.rstrip() + f"\n\n## Capture Update {now}\n\n{content.rstrip()}\n"
        today = datetime.now(timezone.utc).date().isoformat()
        updated = re.sub(r"^updated:\s*.*$", f"updated: {today}", updated, count=1, flags=re.MULTILINE)
        if confidence == "low":
            updated = re.sub(r"^confidence:\s*.*$", "confidence: low", updated, count=1, flags=re.MULTILINE)
        if review_required:
            updated = re.sub(r"^review_required:\s*.*$", "review_required: true", updated, count=1, flags=re.MULTILINE)
        target.write_text(updated, encoding="utf-8")
        log_rel = self.context.append_log("capture_memory_update", title, [rel_path])
        commit = self.context.commit([rel_path, log_rel], f"memory: update {self.context.slugify(title)}")
        return {"path": rel_path, "commit": commit, "embedding_refresh": self.context.refresh_embeddings()}
