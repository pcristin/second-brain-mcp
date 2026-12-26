"""Source ingestion with explicit projection, review, commit and rollback ports."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from .capture_contexts import SourceIngestionContext
import json
from datetime import datetime, timezone
from .file_rollback import rollback_files, snapshot_files
from .memory_capture import SENSITIVE_RE
from .capture_service import PRIVACY_LEVELS
from .memory_validation import MAX_SOURCE_CHARACTERS, clean_content
from .source_projection import write_source_projection
from .triage_save_events import with_classification


@dataclass(frozen=True)
class SourceIngestionService:
    context: SourceIngestionContext

    def ingest_source(
        self,
        title: str,
        content: str,
        source_path: str | None = None,
        source_uri: str | None = None,
        privacy: str = "personal",
        source_type: str = "note",
        notes: str = "",
    ) -> dict[str, Any]:
        self.context.require_write()
        title = self.context.clean_title(title)
        content = clean_content(content, max_characters=MAX_SOURCE_CHARACTERS)
        privacy = self.context.validate_enum(privacy, PRIVACY_LEVELS, "privacy")
        source_type = self.context.clean_title(source_type).lower()
        notes = str(notes or "").strip()
        if notes and SENSITIVE_RE.search(notes):
            raise ValueError("notes appear to contain sensitive material")
        source_path = str(source_path or "").strip()
        if source_path:
            source_path = self.context.clean_sources([source_path])[0]
        source_uri = str(source_uri or source_path or "").strip()
        if source_uri:
            source_uri = self.context.clean_sources([source_uri])[0]
        with self.context.canonical_mutation():
            from .project_writes import check_locked, membership_json
            binding = check_locked(self.context.root)
            project_metadata = {}
            if binding:
                project_metadata = {"scope": binding.scope, "project_memberships_json": membership_json(binding.project_id)}
            slug = self.context.slugify(title)
            today = datetime.now(timezone.utc).date().isoformat()
            raw_dir = self.context.root / "raw" / ("inbox" if privacy == "sensitive" else "sources")
            raw_target = self.context.available_path(raw_dir / f"{today}-{slug}.md")
            summary_target = self.context.available_path(
                self.context.root / "wiki" / "sources" / f"{today}-{slug}.md"
            )
            rollback = snapshot_files(
                self.context.root,
                [
                    raw_target.relative_to(self.context.root).as_posix(),
                    summary_target.relative_to(self.context.root).as_posix(),
                    "wiki/sources/index.md",
                    "reviews/inbox.md",
                    "wiki/log.md",
                ],
            )
            try:
                projection = write_source_projection(
                    self.context.projection,
                    title=title,
                    content=content,
                    source_path=source_path,
                    source_uri=source_uri,
                    privacy=privacy,
                    source_type=source_type,
                    notes=notes,
                    project_metadata=project_metadata,
                    projection_date=today,
                )
                review_content = (
                    "Review the ingested source before canonical promotion.\n"
                    "- Routing reasons: source_ingest_requires_review\n"
                    f"- Source summary: `{projection['summary_path']}`\n"
                    f"- Raw source: `{projection['raw_path']}`\n"
                    f"- Source type: {source_type}\n"
                    "- Confidence: medium\n"
                    "- Provenance JSON: "
                    + json.dumps(
                        {
                            "sources": [projection["summary_path"], projection["raw_path"]],
                            "source_uri": source_uri,
                            "trust_zone": "external",
                            "speaker": "external_source",
                            "speaker_role": "source",
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                )
                review_entry = self.context.append_entry(title, review_content, privacy)
                review_rel = review_entry["path"]
                projection["review"].update(review_entry)
                projection["changed_paths"].append(review_rel)
                log_rel = self.context.append_log("ingest_source", projection["content_hash"], [])
                commit = self.context.commit(
                    [*projection["changed_paths"], log_rel],
                    f"source: ingest {slug}",
                )
                if (self.context.root / ".git").exists() and not commit.get("committed"):
                    raise RuntimeError("source ingestion commit failed")
            except Exception:
                rollback_files(self.context.root, rollback)
                raise
            result = {
                key: value
                for key, value in projection.items()
                if key != "changed_paths"
            }
            result["commit"] = commit
            result["embedding_refresh"] = (
                self.context.refresh_embeddings()
            )
            if privacy in {"personal", "public"} and result.get("raw_path", "").startswith(
                "raw/sources/"
            ):
                result["connection_guidance"] = {
                    "tool": "connect_source_to_projects",
                    "source_path": result["raw_path"],
                }
            if self.context.workflow_enabled() and privacy in {'personal','public'} and result.get('raw_path','').startswith('raw/sources/'):
                result['novelty_guidance']={'orchestration':'caller_driven','automatic':False,'tool':'assess_novelty','source_path':result['raw_path'],'exclude_comparison_paths':[result['summary_path']],'comparison_selection':'Retrieve related canonical memories; compare only after this save has committed.'}
            return with_classification(result)
