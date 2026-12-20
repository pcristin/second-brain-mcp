"""Deterministic integrity checks for retained connector projections."""

from __future__ import annotations

import hashlib
from typing import Any, Callable
from dataclasses import dataclass
from pathlib import Path
from .source_projection import SourceProjectionContext

from .file_rollback import reject_symlink_path
from .source_projection import _raw_markdown, _summary_markdown


@dataclass(frozen=True)
class ConnectorProjectionContext:
    root: Path
    strip_frontmatter: Callable[[str], str]
    projection: SourceProjectionContext


def retained_source_content(
    context: ConnectorProjectionContext,
    envelope: dict[str, Any],
) -> str | None:
    path = reject_symlink_path(context.root, envelope["raw_path"])
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8", errors="replace")
    body = context.strip_frontmatter(text).strip()
    lines = body.splitlines()
    if not lines or lines[0].strip() != f"# {envelope['title']}":
        return None
    content = "\n".join(lines[1:]).strip()
    digest = "sha256:" + hashlib.sha256(
        content.encode("utf-8")
    ).hexdigest()
    if digest != envelope["content_hash"]:
        return None
    expected = _raw_markdown(
        context.projection,
        title=envelope["title"],
        content=content,
        source_path=envelope["source_path"],
        source_uri=envelope["source_uri"],
        privacy=envelope["privacy"],
        source_type=envelope["content_type"],
        content_hash=envelope["content_hash"],
        today=envelope["received_at"][:10],
    )
    return content if text == expected else None


def summary_matches(
    context: ConnectorProjectionContext,
    envelope: dict[str, Any],
    content: str,
) -> bool:
    path = reject_symlink_path(context.root, envelope["summary_path"])
    if not path.is_file():
        return False
    expected = _summary_markdown(
        context.projection,
        title=envelope["title"],
        content=content,
        raw_rel=envelope["raw_path"],
        source_uri=envelope["source_uri"],
        privacy=envelope["privacy"],
        source_type=envelope["content_type"],
        content_hash=envelope["content_hash"],
        notes="",
        provenance=connector_provenance(envelope),
        today=envelope["received_at"][:10],
    )
    return path.read_text(
        encoding="utf-8",
        errors="replace",
    ) == expected


def connector_provenance(
    envelope: dict[str, Any],
) -> dict[str, str]:
    return {
        "connector": envelope["connector"],
        "connector_event_id": envelope["event_id"],
        "connector_event_type": envelope["event_type"],
        "connector_event_key": envelope["event_key"],
        "observed_at": envelope["observed_at"],
        "content_type": envelope["content_type"],
    }
