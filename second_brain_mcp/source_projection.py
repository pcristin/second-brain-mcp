"""Write external source evidence without committing or refreshing indexes."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SourceProjectionContext:
    """Named projection ports shared by ingestion and connector services."""
    root: Path
    _slugify: Callable[[str], str]
    _available_path: Callable[[Path], Path]
    _yaml_scalar: Callable[[Any], str]
    _extract_facts: Callable[[str], list[str]]
    _append_index_link: Callable[[Path, str, str], bool]


def write_source_projection(
    vault: SourceProjectionContext,
    *,
    title: str,
    content: str,
    source_path: str,
    source_uri: str,
    privacy: str,
    source_type: str,
    notes: str,
    provenance: dict[str, str] | None = None,
    project_metadata: dict[str, str] | None = None,
    preferred_slug: str | None = None,
    projection_date: str | None = None,
) -> dict[str, Any]:
    """Write raw and review-required summary artifacts inside a caller lock."""

    today = (
        projection_date
        or datetime.now(timezone.utc).date().isoformat()
    )
    slug = vault._slugify(preferred_slug or title)
    content_hash = (
        "sha256:"
        + hashlib.sha256(content.encode("utf-8")).hexdigest()
    )
    raw_dir = (
        vault.root
        / "raw"
        / ("inbox" if privacy == "sensitive" else "sources")
    )
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_candidate = raw_dir / f"{today}-{slug}.md"
    raw_target = (
        raw_candidate
        if preferred_slug
        else vault._available_path(raw_candidate)
    )
    raw_rel = raw_target.relative_to(vault.root).as_posix()
    raw_target.write_text(
        _raw_markdown(
            vault,
            title=title,
            content=content,
            source_path=source_path,
            source_uri=source_uri,
            privacy=privacy,
            source_type=source_type,
            content_hash=content_hash,
            project_metadata=project_metadata,
            today=today,
        ),
        encoding="utf-8",
    )

    summary_candidate = vault.root / "wiki" / "sources" / f"{today}-{slug}.md"
    summary_target = (
        summary_candidate
        if preferred_slug
        else vault._available_path(summary_candidate)
    )
    summary_rel = summary_target.relative_to(vault.root).as_posix()
    summary = write_source_summary_projection(
        vault,
        title=title,
        content=content,
        raw_rel=raw_rel,
        summary_rel=summary_rel,
        source_uri=source_uri,
        privacy=privacy,
        source_type=source_type,
        content_hash=content_hash,
        notes=notes,
        provenance={**(provenance or {}), **(project_metadata or {})},
        today=today,
    )
    return {
        "raw_path": raw_rel,
        "summary_path": summary_rel,
        "source_uri": source_uri,
        "source_type": source_type,
        "privacy": privacy,
        "content_hash": content_hash,
        "review_required": True,
        "review": {
            "status": "unresolved",
            "reason": "source_ingest_requires_review",
            "summary_path": summary_rel,
        },
        "changed_paths": [
            raw_rel,
            *summary["changed_paths"],
        ],
    }


def write_source_summary_projection(
    vault: SourceProjectionContext,
    *,
    title: str,
    content: str,
    raw_rel: str,
    summary_rel: str,
    source_uri: str,
    privacy: str,
    source_type: str,
    content_hash: str,
    notes: str,
    provenance: dict[str, str],
    today: str,
) -> dict[str, Any]:
    summary_target = vault.root / summary_rel
    summary_target.parent.mkdir(parents=True, exist_ok=True)
    summary_target.write_text(
        _summary_markdown(
            vault,
            title=title,
            content=content,
            raw_rel=raw_rel,
            source_uri=source_uri,
            privacy=privacy,
            source_type=source_type,
            content_hash=content_hash,
            notes=notes,
            provenance=provenance,
            today=today,
        ),
        encoding="utf-8",
    )
    source_index = vault.root / "wiki" / "sources" / "index.md"
    if not source_index.exists():
        source_index.write_text("# Sources\n", encoding="utf-8")
    changed_paths = [summary_rel]
    if vault._append_index_link(source_index, title, summary_rel):
        changed_paths.append(
            source_index.relative_to(vault.root).as_posix()
        )
    return {
        "summary_path": summary_rel,
        "changed_paths": changed_paths,
    }


def _raw_markdown(
    vault: SourceProjectionContext,
    *,
    title: str,
    content: str,
    source_path: str,
    source_uri: str,
    privacy: str,
    source_type: str,
    content_hash: str,
    today: str,
    project_metadata: dict[str, str] | None = None,
) -> str:
    project_text = "".join(f"{k}: {vault._yaml_scalar(v)}\n" for k, v in (project_metadata or {}).items())
    return (
        "---\n"
        f"title: {vault._yaml_scalar(title)}\n"
        "type: raw-source\n"
        f"privacy: {vault._yaml_scalar(privacy)}\n"
        f"source_type: {vault._yaml_scalar(source_type)}\n"
        f"created: {today}\n"
        f"updated: {today}\n"
        f"source_uri: {vault._yaml_scalar(source_uri)}\n"
        f"source_path: {vault._yaml_scalar(source_path)}\n"
        f"content_hash: {vault._yaml_scalar(content_hash)}\n"
        f"{project_text}"
        "---\n\n"
        f"# {title}\n\n"
        f"{content.rstrip()}\n"
    )


def _summary_markdown(
    vault: SourceProjectionContext,
    *,
    title: str,
    content: str,
    raw_rel: str,
    source_uri: str,
    privacy: str,
    source_type: str,
    content_hash: str,
    notes: str,
    provenance: dict[str, str],
    today: str,
) -> str:
    facts = vault._extract_facts(content)
    facts_text = (
        "\n".join(f"- {fact}" for fact in facts)
        or "- No durable facts extracted."
    )
    provenance_text = "".join(
        f"{key}: {vault._yaml_scalar(value)}\n"
        for key, value in provenance.items()
    )
    return (
        "---\n"
        f"title: {vault._yaml_scalar(title)}\n"
        "type: source\n"
        "status: active\n"
        f"privacy: {vault._yaml_scalar(privacy)}\n"
        f"created: {today}\n"
        f"updated: {today}\n"
        f"source_ref: {vault._yaml_scalar(raw_rel)}\n"
        f"source_type: {vault._yaml_scalar(source_type)}\n"
        f"source_uri: {vault._yaml_scalar(source_uri)}\n"
        f"content_hash: {vault._yaml_scalar(content_hash)}\n"
        f"{provenance_text}"
        "trust_zone: external\n"
        "speaker: external_source\n"
        "speaker_role: source\n"
        "confidence: medium\n"
        "review_required: true\n"
        "---\n\n"
        f"# {title}\n\n"
        "Related: [[Wiki Index]], [[Sources]]\n\n"
        "## Source Reference\n\n"
        f"- Raw source: `{raw_rel}`\n"
        f"- Source URI: {source_uri or 'not provided'}\n"
        f"- Content hash: `{content_hash}`\n\n"
        "## Durable Facts\n\n"
        f"{facts_text}\n\n"
        "## Related Pages\n\n"
        "- [[Wiki Index]]\n\n"
        "## Promotion Review\n\n"
        "- Status: unresolved\n"
        "- Reason: source_ingest_requires_review\n"
        "- Canonical memories must be created through an explicit trusted "
        "save or review promotion path.\n\n"
        "## Open Questions\n\n"
        "- Review and connect this source to relevant goals, projects, "
        "people, or concepts.\n\n"
        "## Notes\n\n"
        f"{notes or 'No additional notes.'}\n"
    )
