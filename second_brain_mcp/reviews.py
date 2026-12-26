"""Pure helpers for review inbox parsing and promotion."""

from __future__ import annotations

import hashlib
import json
import re
from uuid import UUID


PROVENANCE_PREFIX = "- Provenance JSON:"
_HEADINGS = re.compile(r"^##\s+(.+)$", re.MULTILINE)


def project_line(project_id: str) -> str:
    return f"- Project ID: {project_id}\n" if project_id else ""


def review_project(block: str) -> str:
    """Only the structural field before the indented context assigns a parent."""
    fields = re.findall(r"^- Project ID:(.*)$", block.partition("\n- Context:")[0], re.MULTILINE)
    if not fields:
        return ""
    if len(fields) != 1 or fields[0] != " " + str(UUID(fields[0].strip())):
        raise ValueError("invalid review project")
    return fields[0].strip()


def project_blocks(raw: bytes, project_id: str) -> bytes:
    """Filter before parsing, including raw output, archives and pagination."""
    text = raw.decode("utf-8")
    starts = [match.start() for match in _HEADINGS.finditer(text)]
    selected = []
    for start, end in zip(starts, starts[1:] + [len(text)]):
        block = text[start:end]
        try:
            if review_project(block) == project_id:
                selected.append(block)
        except ValueError:
            continue
    return "".join(selected).encode("utf-8")


def review_id_for_heading(heading: str) -> str:
    """Return a stable, callback-safe identity for one exact review heading."""
    return hashlib.sha256(heading.strip().encode("utf-8")).hexdigest()[:16]


def review_id_for_entry(heading: str, content: str, privacy: str) -> str:
    identity = "\0".join((heading.strip(), content.rstrip(), privacy.strip()))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def review_id_for_block(heading: str, block: str) -> str:
    explicit = re.search(
        r"^- Review ID:\s*([0-9a-f]{16})\s*$",
        block,
        flags=re.MULTILINE,
    )
    return explicit.group(1) if explicit else review_id_for_heading(heading)


def review_heading_title(heading: str) -> str:
    value = heading.strip()
    if value.startswith("[") and "]" in value:
        value = value.split("]", 1)[1].strip()
    return value


def review_status(block: str, fallback: str = "") -> str:
    match = re.search(r"^- Status:\s*(\S.*)$", block, flags=re.MULTILINE)
    return match.group(1).strip() if match else fallback


def review_context_content(block: str) -> str:
    lines = block.splitlines()
    start = next(
        (index for index, line in enumerate(lines) if line.startswith("- Context:")),
        None,
    )
    if start is None:
        return ""
    content = [lines[start].split(":", 1)[1].strip()]
    excluded = (
        "- Review ID:",
        "- Status:",
        "- Privacy:",
        "- Promoted to:",
        "- Promoted at:",
        "- Resolved at:",
        "- Resolution:",
    )
    for line in lines[start + 1 :]:
        if line.startswith(("- Resolved at:", "- Resolution:")):
            break
        if line.startswith("## ") or line.startswith(excluded):
            continue
        content.append(line[2:] if line.startswith("  ") else line)
    return "\n".join(content).strip()


def review_block_content(block: str) -> str:
    return "\n".join(
        line.lstrip("- ").strip()
        for line in review_context_content(block).splitlines()
        if not line.strip().startswith(PROVENANCE_PREFIX)
    ).strip()


def review_provenance(block: str) -> dict:
    for line in block.splitlines():
        clean = line.strip()
        if not clean.startswith(PROVENANCE_PREFIX):
            continue
        try:
            value = json.loads(clean.removeprefix(PROVENANCE_PREFIX).strip())
        except json.JSONDecodeError:
            return {}
        return value if isinstance(value, dict) else {}
    return {}


def review_items(text: str, *, default_status: str) -> list[dict]:
    """Parse review blocks while preserving the raw Markdown response."""
    matches = list(_HEADINGS.finditer(text))
    items = []
    for index, match in enumerate(matches):
        heading = match.group(1).strip()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        block = text[match.start() : end]
        status = review_status(block)
        resolved_metadata = re.search(
            r"^-(?: Resolved by| Resolution| Memory):",
            block,
            flags=re.MULTILINE,
        )
        if not status and not (default_status == "resolved" and resolved_metadata):
            continue

        def field(name: str, fallback: str = "") -> str:
            value = re.search(
                rf"^- {re.escape(name)}:\s*(.*)$",
                block,
                flags=re.MULTILINE,
            )
            return value.group(1).strip() if value else fallback

        created = re.match(r"^\[([^]]+)\]\s*", heading)
        context = review_context_content(block)
        routing = re.search(
            r"^- Routing reasons:\s*(.*)$",
            context,
            flags=re.MULTILINE,
        )
        confidence = re.search(
            r"^- Confidence:\s*(.*)$",
            context,
            flags=re.MULTILINE,
        )
        provenance = re.search(
            rf"^{re.escape(PROVENANCE_PREFIX)}\s*(.*)$",
            context,
            flags=re.MULTILINE,
        )
        items.append(
            {
                "review_id": review_id_for_block(heading, block),
                "review_sha256": hashlib.sha256(block.encode("utf-8")).hexdigest(),
                "title": review_heading_title(heading),
                "created_at": created.group(1) if created else "",
                "status": status or default_status,
                "privacy": field("Privacy"),
                "context": context,
                "routing_reasons": (
                    [part.strip() for part in routing.group(1).split(",") if part.strip()]
                    if routing
                    else []
                ),
                "confidence": confidence.group(1).strip() if confidence else "",
                "provenance": provenance.group(1).strip() if provenance else "",
            }
        )
    return items
