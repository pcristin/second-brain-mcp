"""Review writes and promotion; the supplied mutation guards own locking."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Any
from .review_context import ReviewContext
from datetime import datetime, timezone
from pathlib import Path
from . import project_writes, reviews
from .memory_capture import PAGE_TYPES
from .capture_service import PRIVACY_LEVELS
from .file_rollback import snapshot_files, rollback_files
from .triage_save_events import with_classification
from .gardening_renderers import render_review_status_transition


def _resolve_block(section, project_id):
    # Repair a missing legacy marker only as part of the owner's normal commit.
    if project_id and not reviews.review_project(section):
        line = reviews.project_line(project_id)
        section = section.replace("\n- Status:", f"\n{line}- Status:", 1)
    return render_review_status_transition(section)


@dataclass(frozen=True)
class ReviewService:
    context: ReviewContext

    def append_entry(self, title: str, content: str, privacy: str) -> dict[str, str]:
        binding = project_writes.check_locked(self.context.root)
        project = reviews.project_line(binding.project_id if binding else "")
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        heading = f"[{now}] {title}"
        review_id = reviews.review_id_for_entry(heading, content, privacy)
        path = self.context.root / "reviews" / "inbox.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text("# Review Inbox\n", encoding="utf-8")
        context_lines = content.rstrip().splitlines()
        context = context_lines[0] + "".join(
            f"\n  {line}" for line in context_lines[1:]
        )
        with path.open("a", encoding="utf-8") as handle:
            handle.write(
                "\n"
                f"## {heading}\n\n"
                f"- Review ID: {review_id}\n"
                f"{project}"
                "- Status: unresolved\n"
                f"- Privacy: {privacy}\n"
                f"- Context: {context}\n"
            )
        return {
            "path": path.relative_to(self.context.root).as_posix(),
            "review_id": review_id,
        }

    def append_review(self, title: str, content: str, privacy: str = "personal") -> dict[str, Any]:
        self.context.require_write()
        title = self.context.clean_title(title)
        content = self.context.clean_content(content)
        privacy = self.context.validate_enum(privacy, PRIVACY_LEVELS, "privacy")
        with self.context.mutation():
            review = self.context.append_entry(title, content, privacy)
            rel = review["path"]
            label = f"Sensitive review {review['review_id']}" if privacy == "sensitive" else title
            log_rel = self.context.append_log("review", label, [rel])
            commit = self.context.commit([rel, log_rel], f"memory: add review {self.context.slugify(label)}")
        self.context.after_commit()
        return with_classification({**review, "commit": commit})

    def resolve_review(
        self,
        title: str,
        resolution: str,
        resolved_by: str = "second-brain-mcp",
        review_id: str = "",
        expected_review_sha256: str = "",
    ) -> dict[str, Any]:
        self.context.require_write()
        title = self.context.clean_title(title)
        resolution = "\n  ".join(self.context.clean_content(resolution).splitlines())
        resolved_by = self.context.clean_title(resolved_by)
        with self.context.mutation():
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            inbox = self.context.root / "reviews" / "inbox.md"
            resolved = self.context.root / "reviews" / "resolved.md"
            block = self.context.find_review_block(title, review_id)
            if expected_review_sha256 and hashlib.sha256(block["text"].encode()).hexdigest() != expected_review_sha256:
                raise ValueError("stale_review. Check list_reviews again before resolving")
            # Keep the full decision with the original access label. Avoid copying
            # sensitive titles and reasons into log entries, history and commit names.
            item = reviews.review_items(block["text"], default_status="unresolved")[0]
            project_id = reviews.review_project(block["text"])
            if reviews.is_capture_request(item["title"], block["text"]):
                from .capture_review_promotion import capture_review_project
                try:
                    project_id = capture_review_project(self.context.root, block["text"])
                except ValueError:
                    # Owners may close orphaned reviews without publishing a
                    # project-specific resolution or promoting unverified data.
                    project_id = ""
            private = item["privacy"] == "sensitive"
            label = f"Sensitive review {block['review_id']}" if private else title
            summary = "See original sensitive review." if private else resolution
            privacy_line = "- Privacy: sensitive\n" if private else ""
            inbox_rel = inbox.relative_to(self.context.root).as_posix()
            resolved_rel = resolved.relative_to(self.context.root).as_posix()
            rollback = snapshot_files(
                self.context.root,
                [inbox_rel, resolved_rel, "wiki/log.md"],
            )
            try:
                inbox_text = inbox.read_text(encoding="utf-8")
                before = inbox_text[: block["start"]]
                section = inbox_text[block["start"] : block["end"]]
                after = inbox_text[block["end"] :]
                section = _resolve_block(section, project_id)
                section = section.rstrip() + f"\n- Resolved at: {now}\n- Resolution: {resolution}\n"
                inbox.write_text(before + section + after, encoding="utf-8")
                if not resolved.exists():
                    resolved.write_text("# Resolved Reviews\n", encoding="utf-8")
                with resolved.open("a", encoding="utf-8") as handle:
                    handle.write(
                        "\n"
                        f"## [{now}] {label}\n\n"
                        f"- Review ID: {block['review_id']}\n"
                        f"{reviews.project_line(project_id)}"
                        f"{privacy_line}"
                        f"- Resolved by: {resolved_by}\n"
                        f"- Resolution: {summary}\n"
                    )
                log_rel = self.context.append_log("resolve_review", label, [inbox_rel, resolved_rel])
                commit = self.context.commit(
                    [inbox_rel, resolved_rel, log_rel],
                    f"review: resolve {self.context.slugify(label)}",
                )
                if (self.context.root / ".git").exists() and not commit.get("committed"):
                    raise RuntimeError("review resolution commit failed")
            except Exception:
                rollback_files(self.context.root, rollback)
                raise
        self.context.after_commit()
        return {"path": resolved_rel, "commit": commit}

    def promote_review_to_memory(
        self,
        title: str,
        page_type: str = "query",
        content: str = "",
        privacy: str = "personal",
        status: str = "active",
        confidence: str = "medium",
        review_id: str = "",
    ) -> dict[str, Any]:
        self.context.require_write()
        title = self.context.clean_title(title)
        with self.context.canonical_mutation():
            block = self.context.find_review_block(title, review_id)
            provenance = self.context.review_provenance(block["text"])
            project_id = reviews.review_project(block["text"])
            from .capture_review_promotion import capture_promotion_provenance
            capture_provenance = capture_promotion_provenance(
                self.context.root, block["text"], content=content, privacy=privacy,
            )
            if capture_provenance is not None:
                provenance = capture_provenance
                project_id = capture_provenance.get("approved_project_id", "")
            original_sources = provenance.pop("sources", [])
            if not isinstance(original_sources, list):
                original_sources = []
            ingested_source = page_type == "source" and any(
                Path(source).parts[:2] == ("wiki", "sources")
                and ".." not in Path(source).parts
                and source.endswith(".md")
                for source in original_sources
            )
            if ingested_source and not str(content or "").strip():
                raise ValueError("content is required to promote an ingested source")
            memory_content = self.context.clean_content(
                content or self.context.review_block_content(block["text"])
            )
            inbox = self.context.root / "reviews" / "inbox.md"
            resolved = self.context.root / "reviews" / "resolved.md"
            inbox_rel = inbox.relative_to(self.context.root).as_posix()
            resolved_rel = resolved.relative_to(self.context.root).as_posix()
            today = datetime.now(timezone.utc).date().isoformat()
            requested = self.context.root / "wiki" / PAGE_TYPES[page_type] / f"{today}-{self.context.slugify(title)}.md"
            memory_target = self.context.available_path(requested)
            memory_rel = memory_target.relative_to(self.context.root).as_posix()
            page_index = (
                f"wiki/{PAGE_TYPES[page_type]}/index.md"
                if PAGE_TYPES[page_type]
                else "wiki/index.md"
            )
            rollback = snapshot_files(
                self.context.root,
                [
                    memory_rel,
                    "wiki/index.md",
                    page_index,
                    "wiki/log.md",
                    inbox_rel,
                    resolved_rel,
                ],
            )
            try:
                with project_writes.for_promotion(self.context.root, project_id, provenance.get("scope")):
                    memory = self.context.save_memory(
                        title=title,
                        content=memory_content,
                        page_type=page_type,
                        privacy=privacy,
                        status=status,
                        confidence=confidence,
                        review_required=False,
                        sources=["reviews/inbox.md", *original_sources],
                        speaker=provenance.get("speaker", "user"),
                        speaker_role=provenance.get("speaker_role", "owner"),
                        scope=provenance.get("scope", "global"),
                        observed_at=provenance.get("observed_at", ""),
                        valid_from=provenance.get("valid_from", ""),
                        valid_until=provenance.get("valid_until", ""),
                        trust_zone="reviewed" if ingested_source and capture_provenance is None else provenance.get("trust_zone", ""),
                        retention=provenance.get("retention", ""),
                        lineage_parent=provenance.get("lineage_parent", ""),
                        source_uri=provenance.get("source_uri", ""),
                        force_unique=True,
                        _defer_commit=True,
                        **({"_preserve_unknown_observed_at": True} if capture_provenance is not None else {}),
                    )
                memory_path = memory["path"]
                now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                text = inbox.read_text(encoding="utf-8")
                before = text[: block["start"]]
                section = text[block["start"] : block["end"]]
                after = text[block["end"] :]
                section = _resolve_block(section, project_id)
                if "Promoted to:" not in section:
                    section = section.rstrip() + f"\n- Promoted to: `{memory_path}`\n- Promoted at: {now}\n"
                inbox.write_text(before + section + after, encoding="utf-8")
                if not resolved.exists():
                    resolved.write_text("# Resolved Reviews\n", encoding="utf-8")
                with resolved.open("a", encoding="utf-8") as handle:
                    handle.write(
                        "\n"
                        f"## [{now}] {title}\n\n"
                        f"- Review ID: {block['review_id']}\n"
                        f"{reviews.project_line(project_id)}"
                        "- Resolution: promoted to memory\n"
                        f"- Memory: `{memory_path}`\n"
                    )
                log_rel = self.context.append_log("promote_review_to_memory", title, [memory_path, inbox_rel, resolved_rel])
                changed_paths = [*memory.pop("_changed_paths", []), inbox_rel, resolved_rel, log_rel]
                review_commit = self.context.commit(
                    changed_paths,
                    f"review: promote {self.context.slugify(title)}",
                )
                if (self.context.root / ".git").exists() and not review_commit.get("committed"):
                    raise RuntimeError("review promotion commit failed")
            except Exception:
                rollback_files(self.context.root, rollback)
                raise
            embedding_refresh = self.context.refresh_embeddings()
            return with_classification({
                "memory_path": memory_path,
                "review_path": inbox_rel,
                "memory_commit": review_commit,
                "review_commit": review_commit,
                "embedding_refresh": embedding_refresh,
            })
