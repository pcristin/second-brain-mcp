"""Deterministic candidate construction for memory gardening."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from .frontmatter import yaml_scalar
from .gardening_renderers import (
    MAX_PROPOSAL_PREVIEW_BYTES,
    _frontmatter_field_line,
    _frontmatter_match,
    _line_citation,
    _resolution_relations,
    canonical_json,
    normalize_body,
    parse_page,
    render_consolidation_source,
    render_review_resolution,
    replace_frontmatter,
    review_records,
    sha256_bytes,
)
from .memory_capture import PAGE_TYPES
from .memory_paths import infer_page_type
from .trust_policy import TrustZone, can_influence_default_recall, trust_zone_for_path

CONFLICT_FIELDS = (
    "valid_from",
    "valid_until",
    "trust_zone",
    "supersedes",
    "superseded_by",
    "contradiction",
    "contradiction_of",
    "contradicts",
    "conflicts_with",
    "speaker",
    "speaker_role",
    "authority",
    "confidence",
    "source_uri",
    "source_ref",
    "privacy",
    "retention",
)
GARDENABLE_PRIVACY = {"", "public", "personal"}


def _page_document(item: dict[str, Any]) -> dict[str, Any] | None:
    parsed = parse_page(item["text"])
    if parsed is None:
        return None
    metadata, frontmatter, body = parsed
    path = item["path"]
    page_type = str(metadata.get("type") or infer_page_type(path)).strip()
    if page_type not in PAGE_TYPES or page_type in {"log", "overview"}:
        return None
    zone = trust_zone_for_path(path, metadata)
    if zone not in {TrustZone.CANONICAL, TrustZone.REVIEWED}:
        return None
    if not can_influence_default_recall(zone):
        return None
    privacy = str(metadata.get("privacy") or "personal").strip().casefold()
    if privacy not in GARDENABLE_PRIVACY:
        return None
    return {
        **item,
        "metadata": metadata,
        "frontmatter": frontmatter,
        "body": body,
        "normalized_body": normalize_body(body),
        "page_type": page_type,
        "scope": str(metadata.get("scope", "")).strip(),
        "zone": str(zone),
    }


def _proposal(
    *,
    kind: str,
    targets: list[str],
    expected_hashes: dict[str, str | None],
    evidence: list[dict[str, Any]],
    reason: str,
    before: dict[str, str],
    after: dict[str, str],
    preview_mode: str,
    preview_anchors: dict[str, Any],
    source_date: str = "",
) -> dict[str, Any] | None:
    preview_bytes = sum(
        len(value.encode("utf-8")) for value in (*before.values(), *after.values())
    )
    if preview_bytes > MAX_PROPOSAL_PREVIEW_BYTES:
        return None
    targets = sorted(targets)
    evidence = sorted(
        evidence,
        key=lambda item: (
            str(item.get("path", "")),
            int(item.get("line_start", 0)),
            str(item.get("role", "")),
        ),
    )
    evidence_hashes = sorted(
        {str(item.get("content_sha256", "")) for item in evidence if item.get("content_sha256")}
    )
    identity = {
        "kind": kind,
        "targets": targets,
        "expected_hashes": expected_hashes,
        "evidence_hashes": evidence_hashes,
        "preview_mode": preview_mode,
        "preview_anchors": preview_anchors,
        "before": before,
        "after": after,
    }
    proposal_id = sha256_bytes(canonical_json(identity).encode("utf-8"))
    proposal: dict[str, Any] = {
        "proposal_id": proposal_id,
        "kind": kind,
        "targets": targets,
        "expected_hashes": expected_hashes,
        "evidence": evidence,
        "reason": reason,
        "confidence": "high",
        "before": before,
        "after": after,
        "preview_mode": preview_mode,
        "preview_anchors": preview_anchors,
    }
    if source_date:
        proposal["source_date"] = source_date
    proposal["payload_hash"] = sha256_bytes(canonical_json(proposal).encode("utf-8"))
    proposal["_source_date_sort"] = source_date
    return proposal


def build_proposals(
    *,
    scope: str,
    pages: list[dict[str, Any]],
    queue_items: list[dict[str, Any]],
    inbox_bytes: bytes,
    resolved_bytes: bytes,
    inbox_exists: bool,
    resolved_exists: bool,
    all_page_paths: set[str],
) -> tuple[list[dict[str, Any]], bool]:
    """Build deterministic eligible proposals from one pinned source snapshot."""
    inbox_text = inbox_bytes.decode("utf-8")
    resolved_text = resolved_bytes.decode("utf-8")
    inbox_hash = sha256_bytes(inbox_bytes)
    resolved_hash = sha256_bytes(resolved_bytes)
    inbox_records = review_records(inbox_text, "reviews/inbox.md", inbox_hash)
    resolved_records = review_records(resolved_text, "reviews/resolved.md", resolved_hash)
    resolved_ids = {item["review_id"] for item in resolved_records if item["status"]}
    inbox_by_id: dict[str, list[dict[str, Any]]] = {}
    for record in inbox_records:
        inbox_by_id.setdefault(record["review_id"], []).append(record)

    documents = [document for item in pages if (document := _page_document(item)) is not None]
    documents_by_path = {document["path"]: document for document in documents}
    relation_index: dict[str, list[dict[str, Any]]] = {}
    for document in documents:
        if document["zone"] != TrustZone.CANONICAL:
            continue
        if scope and document["scope"] and document["scope"] != scope:
            continue
        for relation in _resolution_relations(
            document["path"], document["text"], document["content_sha256"]
        ):
            relation_index.setdefault(relation["review_id"], []).append(relation)

    proposals: list[dict[str, Any]] = []
    preview_conflict = False
    for item in queue_items:
        review_id = str(item.get("review_id", ""))
        if item.get("status") != "unresolved" or review_id in resolved_ids:
            continue
        records = inbox_by_id.get(review_id, [])
        if len(records) != 1:
            continue
        record = records[0]
        if record["privacy"].strip().casefold() not in GARDENABLE_PRIVACY:
            continue
        if scope and record["scope"] and record["scope"] != scope:
            continue
        relations = []
        for relation in relation_index.get(review_id, []):
            document = documents_by_path.get(relation["path"])
            if document is None:
                continue
            expected_scope = record["scope"] or scope
            if expected_scope and document["scope"] != expected_scope:
                continue
            relations.append(relation)
        if not relations:
            continue
        try:
            rendered = render_review_resolution(
                inbox_text,
                resolved_text,
                record,
                relations,
                resolved_exists=resolved_exists,
            )
        except ValueError:
            continue
        queue_evidence = []
        for field_name in ("Review ID", "Status"):
            field = record["fields"].get(field_name)
            if field:
                queue_evidence.append(
                    _line_citation(
                        path="reviews/inbox.md",
                        content_hash=inbox_hash,
                        role="review_item",
                        line_start=field[1],
                        line_end=field[1],
                        excerpt=f"- {field_name}: {field[0]}",
                        review_id=review_id,
                    )
                )
        if record["created_at"]:
            queue_evidence.append(
                _line_citation(
                    path="reviews/inbox.md",
                    content_hash=inbox_hash,
                    role="review_source_date",
                    line_start=record["line_start"],
                    line_end=record["line_start"],
                    excerpt=f"## {record['heading']}",
                    review_id=review_id,
                    source_date=record["created_at"],
                    source_date_field="review_heading",
                )
            )
        evidence = [*queue_evidence, *relations]
        targets = ["reviews/inbox.md", "reviews/resolved.md"]
        proposal = _proposal(
            kind="resolve_review",
            targets=targets,
            expected_hashes={
                "reviews/inbox.md": inbox_hash if inbox_exists else None,
                "reviews/resolved.md": resolved_hash if resolved_exists else None,
            },
            evidence=evidence,
            reason="An eligible canonical page explicitly identifies this unresolved review ID.",
            before=rendered["before"],
            after=rendered["after"],
            preview_mode="review_segments",
            preview_anchors=rendered["anchors"],
            source_date=record["created_at"],
        )
        if proposal is None:
            preview_conflict = True
            continue
        proposals.append(proposal)

    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for document in documents:
        metadata = document["metadata"]
        if (
            not document["scope"]
            or metadata.get("status", "").casefold() != "active"
            or metadata.get("consolidated_into", "").strip()
            or not document["normalized_body"]
            or (scope and document["scope"] != scope)
        ):
            continue
        key = (document["scope"], document["page_type"], document["normalized_body"])
        groups.setdefault(key, []).append(document)
    for (group_scope, page_type, body), members in groups.items():
        members.sort(key=lambda item: item["path"])
        if len(members) < 2 or _metadata_conflicts(members):
            continue
        body_hash = sha256_bytes(body.encode("utf-8"))
        digest = sha256_bytes(
            canonical_json([group_scope, page_type, body_hash]).encode("utf-8")
        )[:16]
        folder = PAGE_TYPES[page_type]
        target = f"wiki/{folder + '/' if folder else ''}consolidated-{digest}.md"
        if target in all_page_paths:
            preview_conflict = True
            continue
        lineage = []
        evidence = []
        expected: dict[str, str | None] = {target: None}
        before: dict[str, str] = {target: ""}
        after: dict[str, str] = {}
        source_date = ""
        for member in members:
            member_path = member["path"]
            expected[member_path] = member["content_sha256"]
            before[member_path] = member["text"]
            after[member_path] = render_consolidation_source(member["text"], target)
            lineage.append(
                {
                    "path": member_path,
                    "content_sha256": member["content_sha256"],
                    "frontmatter": member["frontmatter"],
                }
            )
            body_lines = member["body"].splitlines()
            nonblank = next(
                ((index, line) for index, line in enumerate(body_lines, start=1) if line.strip()),
                (1, ""),
            )
            parsed = _frontmatter_match(member["text"])
            body_line_start = (
                len(member["text"][: parsed.end()].splitlines()) + nonblank[0]
                if parsed
                else nonblank[0]
            )
            citation = _line_citation(
                path=member_path,
                content_hash=member["content_sha256"],
                role="duplicate_memory",
                line_start=body_line_start,
                line_end=body_line_start,
                excerpt=nonblank[1][:240],
                normalized_body_sha256=body_hash,
            )
            evidence.append(citation)
            created_line = _frontmatter_field_line(member["text"], "created")
            if created_line and member["metadata"].get("created"):
                evidence.append(
                    _line_citation(
                        path=member_path,
                        content_hash=member["content_sha256"],
                        role="memory_source_date",
                        line_start=created_line[0],
                        line_end=created_line[0],
                        excerpt=created_line[1],
                        source_date=member["metadata"]["created"],
                        source_date_field="created",
                    )
                )
            source_date = max(source_date, str(member["metadata"].get("created", "")))
        title = str(members[0]["metadata"].get("title") or Path(members[0]["path"]).stem)
        lineage_json = canonical_json(lineage)
        after[target] = (
            "---\n"
            f"type: {yaml_scalar(page_type)}\n"
            f"title: {yaml_scalar('Consolidated ' + title)}\n"
            f"scope: {yaml_scalar(group_scope)}\n"
            "status: active\n"
            "trust_zone: canonical\n"
            f"source_lineage_json: {yaml_scalar(lineage_json)}\n"
            "---\n\n"
            f"{body}\n"
        )
        proposal = _proposal(
            kind="consolidate",
            targets=[*expected],
            expected_hashes=expected,
            evidence=evidence,
            reason=(
                "These active canonical pages have the same exact normalized body and scope; "
                "source lineage is retained."
            ),
            before=before,
            after=after,
            preview_mode="full_files",
            preview_anchors={},
            source_date=source_date,
        )
        if proposal is None:
            preview_conflict = True
            continue
        proposals.append(proposal)

    for document in documents:
        metadata = document["metadata"]
        status = metadata.get("status", "").casefold()
        if status != "done" or (scope and document["scope"] != scope):
            continue
        status_line = _frontmatter_field_line(document["text"], "status")
        if status_line is None:
            continue
        archived = replace_frontmatter(document["text"], {"status": "archived"})
        evidence = [
            _line_citation(
                path=document["path"],
                content_hash=document["content_sha256"],
                role="completed_status",
                line_start=status_line[0],
                line_end=status_line[0],
                excerpt=status_line[1],
            )
        ]
        source_date = str(metadata.get("completed_at", ""))
        completed_line = _frontmatter_field_line(document["text"], "completed_at")
        if source_date and completed_line:
            evidence.append(
                _line_citation(
                    path=document["path"],
                    content_hash=document["content_sha256"],
                    role="completed_source_date",
                    line_start=completed_line[0],
                    line_end=completed_line[0],
                    excerpt=completed_line[1],
                    source_date=source_date,
                    source_date_field="completed_at",
                )
            )
        proposal = _proposal(
            kind="archive_completed",
            targets=[document["path"]],
            expected_hashes={document["path"]: document["content_sha256"]},
            evidence=evidence,
            reason=(
                "The canonical page explicitly records status `done`; archiving preserves "
                "its original content."
            ),
            before={document["path"]: document["text"]},
            after={document["path"]: archived},
            preview_mode="full_files",
            preview_anchors={},
            source_date=source_date,
        )
        if proposal is None:
            preview_conflict = True
            continue
        proposals.append(proposal)

    proposals.sort(key=lambda item: item["proposal_id"])
    proposals.sort(key=lambda item: item.get("_source_date_sort", ""), reverse=True)
    proposals.sort(key=lambda item: item["confidence"], reverse=True)
    for proposal in proposals:
        proposal.pop("_source_date_sort", None)
    return proposals, preview_conflict


def _metadata_conflicts(members: list[dict[str, Any]]) -> bool:
    for field in CONFLICT_FIELDS:
        values = {str(member["metadata"].get(field, "")).strip() for member in members}
        if len(values) > 1:
            return True
    return False
