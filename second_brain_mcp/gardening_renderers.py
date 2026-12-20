"""Pure renderers and exact evidence parsers used by gardener previews."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from . import reviews
from .frontmatter import yaml_scalar, yaml_unquote

REVIEW_ID = re.compile(r"^[0-9a-f]{16}$")
RESOLUTION_STATEMENT = re.compile(
    r"^(?:[-*]\s*)?(?:Resolved|Supersedes) review:\s*([0-9a-f]{16})\s*$"
)
MAX_PROPOSAL_PREVIEW_BYTES = 100_000


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _frontmatter_match(text: str) -> re.Match[str] | None:
    return re.match(
        r"\A---(?P<newline>\r?\n)(?P<metadata>.*?)(?P<closing>\r?\n---)(?:\r?\n|\Z)",
        text,
        flags=re.DOTALL,
    )


def parse_page(text: str) -> tuple[dict[str, str], str, str] | None:
    """Return scalar metadata, exact frontmatter, and unnormalized body."""
    match = _frontmatter_match(text)
    if match is None:
        return None
    metadata: dict[str, str] = {}
    for line in match.group("metadata").splitlines():
        if ":" not in line or line[:1].isspace():
            continue
        key, value = line.split(":", 1)
        metadata[key.strip()] = yaml_unquote(value.strip())
    frontmatter = text[: match.end()]
    body = text[match.end() :]
    return metadata, frontmatter, body


def normalize_body(body: str) -> str:
    lines = body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def replace_frontmatter(text: str, updates: dict[str, str | None]) -> str:
    """Purely update scalar frontmatter while preserving the original body."""
    match = _frontmatter_match(text)
    if match is None:
        raise ValueError("memory page must have YAML frontmatter")
    newline = match.group("newline")
    lines = match.group("metadata").splitlines()
    remaining = dict(updates)
    rendered: list[str] = []
    for line in lines:
        key = line.split(":", 1)[0].strip() if ":" in line else ""
        if key in remaining:
            value = remaining.pop(key)
            if value is not None:
                rendered.append(f"{key}: {yaml_scalar(value)}")
        else:
            rendered.append(line)
    for key, value in remaining.items():
        if value is not None:
            rendered.append(f"{key}: {yaml_scalar(value)}")
    body = text[match.end() :]
    return "---" + newline + newline.join(rendered) + newline + "---" + newline + body


def render_consolidation_source(
    text: str, target_path: str, *, consolidated_at: str | None = None
) -> str:
    """Share deterministic gardening and timestamped legacy source rendering."""
    updates: dict[str, str | None] = {"consolidated_into": target_path}
    if consolidated_at is not None:
        updates["consolidated_at"] = consolidated_at
    return replace_frontmatter(text, updates)


def render_review_status_transition(
    block: str, *, from_status: str = "unresolved", to_status: str = "resolved"
) -> str:
    """Purely replace one exact review status line, preserving its line ending."""
    pattern = rf"(?m)^- Status:[ \t]*{re.escape(from_status)}[ \t]*(?=\r?$)"
    rendered, changed = re.subn(pattern, f"- Status: {to_status}", block, count=1)
    if not changed:
        raise ValueError("review item is not unresolved")
    return rendered


def _line_citation(
    *,
    path: str,
    content_hash: str,
    role: str,
    line_start: int,
    line_end: int,
    excerpt: str,
    **fields: Any,
) -> dict[str, Any]:
    citation = {
        "role": role,
        "path": path,
        "content_sha256": content_hash,
        "line_start": line_start,
        "line_end": line_end,
        "excerpt": excerpt,
        "excerpt_sha256": sha256_bytes(excerpt.encode("utf-8")),
    }
    citation.update(fields)
    return citation


def _resolution_relations(
    path: str,
    text: str,
    content_hash: str,
) -> list[dict[str, Any]]:
    """Cite exact `resolves_reviews` IDs or anchored resolution statements."""
    parsed = parse_page(text)
    if parsed is None:
        return []
    _, _, body = parsed
    match = _frontmatter_match(text)
    assert match is not None
    metadata_lines = match.group("metadata").splitlines()
    relations: list[dict[str, Any]] = []

    def add(review_id: str, start: int, end: int, excerpt: str) -> None:
        relations.append(
            _line_citation(
                path=path,
                content_hash=content_hash,
                role="explicit_review_relation",
                line_start=start,
                line_end=end,
                excerpt=excerpt,
                review_id=review_id,
            )
        )

    for index, line in enumerate(metadata_lines):
        key, separator, value = line.partition(":")
        if not separator or key.strip() != "resolves_reviews":
            continue
        row = index + 2
        value = value.strip()
        if value.startswith("[") and value.endswith("]"):
            raw_values = value[1:-1].split(",")
            for raw_id in raw_values:
                review_id = yaml_unquote(raw_id.strip())
                if REVIEW_ID.fullmatch(review_id):
                    add(review_id, row, row, line.strip())
            continue
        if value:
            review_id = yaml_unquote(value)
            if REVIEW_ID.fullmatch(review_id):
                add(review_id, row, row, line.strip())
            continue
        for child_index in range(index + 1, len(metadata_lines)):
            child = metadata_lines[child_index]
            if not child[:1].isspace():
                break
            item = re.fullmatch(r"\s*-\s*(.*?)\s*", child)
            if item:
                review_id = yaml_unquote(item.group(1))
                if REVIEW_ID.fullmatch(review_id):
                    excerpt = "\n".join(metadata_lines[index : child_index + 1])
                    add(review_id, row, child_index + 2, excerpt)

    body_offset = len(text[: match.end()].splitlines())
    for index, line in enumerate(body.splitlines(), start=body_offset + 1):
        statement = RESOLUTION_STATEMENT.fullmatch(line.strip())
        if statement:
            add(statement.group(1), index, index, line.strip())
    unique: dict[tuple[str, int, int], dict[str, Any]] = {}
    for relation in relations:
        key = (relation["review_id"], relation["line_start"], relation["line_end"])
        unique[key] = relation
    return [unique[key] for key in sorted(unique)]


def review_records(text: str, path: str, content_hash: str) -> list[dict[str, Any]]:
    headings = list(re.finditer(r"^##\s+(.+)$", text, flags=re.MULTILINE))
    records = []
    for index, heading_match in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        raw_heading = heading_match.group(1).strip()
        block = text[heading_match.start() : end]
        review_id = reviews.review_id_for_block(raw_heading, block)
        status = reviews.review_status(block)
        if not status and path == "reviews/resolved.md" and re.search(
            r"(?m)^-(?: Resolved by| Resolution| Memory):", block
        ):
            status = "resolved"
        start_line = len(text[: heading_match.start()].splitlines()) + 1
        lines = block.splitlines()
        fields: dict[str, tuple[str, int]] = {}
        for offset, line in enumerate(lines):
            field = re.match(r"^- (Review ID|Status|Privacy):\s*(.*)$", line)
            if field:
                fields[field.group(1)] = (field.group(2).strip(), start_line + offset)
        created = re.match(r"^\[([^]]+)\]\s*", raw_heading)
        provenance = reviews.review_provenance(block)
        records.append(
            {
                "path": path,
                "review_id": review_id,
                "heading": raw_heading,
                "title": reviews.review_heading_title(raw_heading),
                "status": status,
                "created_at": created.group(1) if created else "",
                "scope": str(provenance.get("scope") or "").strip(),
                "privacy": fields.get("Privacy", ("", 0))[0],
                "block": block,
                "start": heading_match.start(),
                "end": end,
                "line_start": start_line,
                "line_end": start_line + max(0, len(lines) - 1),
                "fields": fields,
                "content_sha256": content_hash,
            }
        )
    return records


def render_review_resolution(
    inbox_text: str,
    resolved_text: str,
    review: dict[str, Any],
    relations: list[dict[str, Any]],
    *,
    resolved_exists: bool,
) -> dict[str, Any]:
    """Render exact changed segments and full server-side queue postimages."""
    if review.get("status") != "unresolved" or not relations:
        raise ValueError("review is not eligible for evidence-backed resolution")
    records = [
        item
        for item in review_records(inbox_text, "reviews/inbox.md", "")
        if item["review_id"] == review["review_id"] and item["status"] == "unresolved"
    ]
    if len(records) != 1:
        raise ValueError("review id is missing or ambiguous in the inbox")
    record = records[0]
    old_status = record["fields"].get("Status")
    if old_status is None or old_status[0] != "unresolved":
        raise ValueError("review is not unresolved")
    after_block = render_review_status_transition(
        record["block"], from_status="unresolved", to_status="resolved"
    )
    inbox_after = inbox_text[: record["start"]] + after_block + inbox_text[record["end"] :]

    refs = "; ".join(
        f"`{item['path']}`#L{item['line_start']}-L{item['line_end']} "
        f"(sha256:{item['content_sha256']})"
        for item in sorted(relations, key=lambda item: (item["path"], item["line_start"]))
    )
    entry = (
        f"## {record['heading']}\n\n"
        f"- Review ID: {record['review_id']}\n"
        "- Resolution: supported by explicit canonical evidence\n"
        f"- Evidence: {refs}\n"
    )
    if resolved_exists and resolved_text:
        if resolved_text.endswith("\n\n"):
            joiner = ""
        elif resolved_text.endswith("\n"):
            joiner = "\n"
        else:
            joiner = "\n\n"
        resolved_segment = joiner + entry
        resolved_after = resolved_text + resolved_segment
    else:
        resolved_segment = "# Resolved Reviews\n\n" + entry
        resolved_after = resolved_segment
    segment_prefix = (
        resolved_segment[: -len(entry)] if resolved_segment.endswith(entry) else ""
    )
    prefix = resolved_text + segment_prefix
    resolved_line_start = prefix.count("\n") + 1
    resolved_line_end = resolved_line_start + len(entry.splitlines()) - 1
    anchors = {
        "reviews/inbox.md": {
            "review_id": record["review_id"],
            "line_start": record["line_start"],
            "line_end": record["line_end"],
        },
        "reviews/resolved.md": {
            "review_id": record["review_id"],
            "line_start": resolved_line_start,
            "line_end": resolved_line_end,
            "append": bool(resolved_exists and resolved_text),
        },
    }
    return {
        "before": {
            "reviews/inbox.md": record["block"],
            "reviews/resolved.md": "",
        },
        "after": {
            "reviews/inbox.md": after_block,
            "reviews/resolved.md": resolved_segment,
        },
        "full_files": {
            "reviews/inbox.md": inbox_after,
            "reviews/resolved.md": resolved_after,
        },
        "anchors": anchors,
    }


def _frontmatter_field_line(text: str, field: str) -> tuple[int, str] | None:
    match = _frontmatter_match(text)
    if match is None:
        return None
    for index, line in enumerate(match.group("metadata").splitlines(), start=2):
        if line.startswith(f"{field}:"):
            return index, line.strip()
    return None
