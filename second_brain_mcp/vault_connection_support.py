"""Bounded, read-only source and canonical-project snapshot helpers."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath
from typing import Any

from .connection_context import ConnectionContext
from .frontmatter import parse_frontmatter
from .memory_capture import SENSITIVE_RE
from .memory_validation import MAX_SOURCE_CHARACTERS
from .source_connections import (
    ProjectDocument,
    SourceDocument,
    meaningful_terms,
    named_entities,
    parse_project_document,
    parse_raw_source,
    project_wikilink_references,
)
from .trust_policy import TrustZone, trust_zone_for_path


MAX_EXPLICIT_PROJECTS = 20
MAX_PROJECTS = 20
MAX_PROJECT_METADATA_FILES = 10000
MAX_PROJECT_METADATA_ENTRIES = 30000
MAX_FRONTMATTER_BYTES = 8192
MAX_SOURCE_DOCUMENT_BYTES = MAX_SOURCE_CHARACTERS * 4 + 65536
MAX_PROJECT_DOCUMENT_BYTES = 256000


def _validate_source_path(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not _relative_markdown_path(value)
        or SENSITIVE_RE.search(value)
    ):
        raise ValueError("invalid source path")
    if value.startswith("raw/sources/") and len(PurePosixPath(value).parts) >= 3:
        return value
    if (
        value.startswith("wiki/sources/")
        and len(PurePosixPath(value).parts) >= 3
        and PurePosixPath(value).name != "index.md"
    ):
        return value
    raise ValueError("invalid source path")


def _validate_project_paths(paths: Any) -> list[str] | None:
    if paths is None:
        return None
    if not isinstance(paths, list) or len(paths) > MAX_EXPLICIT_PROJECTS:
        raise ValueError("invalid project paths")
    cleaned: list[str] = []
    for path in paths:
        if (
            not isinstance(path, str)
            or not _relative_markdown_path(path)
            or SENSITIVE_RE.search(path)
            or not path.startswith("wiki/")
            or path.startswith("wiki/sources/")
            or path in {"wiki/index.md", "wiki/log.md"}
        ):
            raise ValueError("invalid project path")
        cleaned.append(path)
    return sorted(set(cleaned))


def _relative_markdown_path(value: str) -> bool:
    if (
        not value
        or len(value) > 512
        or value != value.strip()
        or value.startswith("/")
        or "\\" in value
        or "\x00" in value
        or not value.endswith(".md")
    ):
        return False
    parsed = PurePosixPath(value)
    return (
        parsed.as_posix() == value
        and all(part not in {"", ".", ".."} for part in parsed.parts)
    )


def _load_source(
    context: ConnectionContext,
    requested: str,
) -> tuple[SourceDocument | None, str, tuple[str, str] | None]:
    raw_path = requested
    summary_metadata: dict[str, str] | None = None
    summary_header: tuple[str, str] | None = None
    if requested.startswith("wiki/sources/"):
        summary_metadata, summary_header, status = _read_source_summary_header(
            context, requested
        )
        if status:
            return None, status, None
        raw_path = str(summary_metadata.get("source_ref", ""))
        if not _is_raw_source_path(raw_path):
            return None, "source_integrity_mismatch", None
        if summary_metadata.get("privacy", "").casefold() == "sensitive":
            return None, "source_sensitive", None
        if SENSITIVE_RE.search(summary_metadata.get("source_uri", "")):
            return None, "source_sensitive", None

    try:
        target = context.safe_path(raw_path)
    except (OSError, ValueError):
        return None, "source_integrity_mismatch", None
    if not target.is_file():
        return None, "source_missing", None
    try:
        with target.open("rb") as handle:
            raw = handle.read(MAX_SOURCE_DOCUMENT_BYTES + 1)
        if len(raw) > MAX_SOURCE_DOCUMENT_BYTES:
            return None, "source_too_large", None
    except OSError:
        return None, "source_missing", None
    source = parse_raw_source(raw_path, requested, raw, summary_path=requested if summary_metadata else "")
    if source is None:
        return None, "source_integrity_mismatch", None
    if len(source.content) > MAX_SOURCE_CHARACTERS:
        return None, "source_too_large", None
    privacy = source.metadata.get("privacy", "")
    if privacy.casefold() == "sensitive" or SENSITIVE_RE.search(source.content):
        return None, "source_sensitive", None
    if privacy not in {"personal", "public"}:
        return None, "source_integrity_mismatch", None
    if SENSITIVE_RE.search(source.title) or SENSITIVE_RE.search(
        source.metadata.get("source_uri", "")
    ):
        return None, "source_sensitive", None
    if summary_metadata is not None and not _summary_matches(summary_metadata, source):
        return None, "source_integrity_mismatch", None
    return source, "", summary_header


def _read_source_summary_header(
    context: ConnectionContext,
    path: str,
) -> tuple[dict[str, str] | None, tuple[str, str] | None, str]:
    try:
        target = context.safe_path(path)
        if not target.is_file():
            return None, None, "source_missing"
        with target.open("rb") as handle:
            raw = handle.read(MAX_FRONTMATTER_BYTES + 1)
    except (OSError, ValueError):
        return None, None, "source_missing"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, None, "source_integrity_mismatch"
    from .source_connections import _frontmatter_end

    end = _frontmatter_end(text)
    metadata = parse_frontmatter(text)
    if end is None or metadata is None:
        return None, None, "source_integrity_mismatch"
    if (
        metadata.get("type") != "source"
        or metadata.get("trust_zone") != "external"
        or metadata.get("review_required") != "true"
    ):
        return None, None, "source_integrity_mismatch"
    header = raw[:end].decode("utf-8")
    return metadata, (path, hashlib.sha256(header.encode("utf-8")).hexdigest()), ""


def _summary_matches(metadata: dict[str, str], source: SourceDocument) -> bool:
    for summary_key, raw_key in (
        ("title", "title"),
        ("privacy", "privacy"),
        ("source_uri", "source_uri"),
        ("source_type", "source_type"),
        ("content_hash", "content_hash"),
    ):
        if metadata.get(summary_key, "") != source.metadata.get(raw_key, ""):
            return False
    return metadata.get("source_ref", "") == source.path


def _is_raw_source_path(path: str) -> bool:
    return (
        _relative_markdown_path(path)
        and not SENSITIVE_RE.search(path)
        and path.startswith("raw/sources/")
        and len(PurePosixPath(path).parts) >= 3
    )


def _project_candidates(
    context: ConnectionContext,
    explicit: list[str] | None,
    source_text: str,
) -> tuple[list[tuple[str, dict[str, str]]], dict[str, Any]]:
    source_terms = meaningful_terms(source_text)
    source_entities = named_entities(source_text)
    source_references = project_wikilink_references(source_text)
    paths, scanned, truncated = (
        (explicit, len(explicit), False)
        if explicit is not None
        else _wiki_markdown_paths(context.root / "wiki")
    )
    candidates: list[tuple[int, int, int, str, dict[str, str]]] = []
    excluded = 0
    for rel in paths:
        if SENSITIVE_RE.search(rel):
            excluded += int(explicit is not None)
            continue
        metadata = _read_frontmatter(context, rel)
        if not metadata:
            excluded += int(explicit is not None)
            continue
        if metadata.get("type", "").casefold() != "project":
            excluded += int(explicit is not None)
            continue
        metadata_text = " ".join(metadata.values())
        if SENSITIVE_RE.search(metadata_text) or not _eligible_project(context, rel, metadata):
            excluded += 1
            continue
        candidate_text = " ".join(
            metadata.get(field, "")
            for field in ("title", "scope", "summary", "description", "keywords")
        )
        term_score = len(source_terms & meaningful_terms(candidate_text))
        entity_score = len(source_entities & named_entities(candidate_text))
        exact_reference = (rel, metadata.get("title", "")) in source_references
        candidates.append(
            (-int(exact_reference), -entity_score, -term_score, rel, metadata)
        )
    candidates.sort(key=lambda row: (row[0], row[1], row[2], row[3]))
    count = len(candidates)
    selected = [
        (path, metadata) for _, _, _, path, metadata in candidates[:MAX_PROJECTS]
    ]
    warnings = []
    if truncated:
        warnings.append("project_metadata_scan_truncated")
    if count > len(selected):
        warnings.append("project_candidates_omitted")
    if excluded:
        warnings.append("project_pages_excluded")
    return selected, {
        "candidate_count": count,
        "excluded_count": excluded,
        "scanned_files": scanned,
        "truncated": truncated,
        "warnings": warnings,
    }


def _read_frontmatter(context: ConnectionContext, rel: str) -> dict[str, str] | None:
    try:
        target = context.safe_path(rel)
        if not target.is_file():
            return None
        with target.open("rb") as handle:
            raw = handle.read(MAX_FRONTMATTER_BYTES + 1)
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    from .source_connections import _frontmatter_end, _parse_connection_frontmatter

    end = _frontmatter_end(text)
    return _parse_connection_frontmatter(text[:end]) if end is not None else None


def _eligible_project(context: ConnectionContext, path: str, metadata: dict[str, str]) -> bool:
    privacy = metadata.get("privacy", "personal").strip().casefold()
    if privacy not in {"personal", "public"}:
        return False
    if trust_zone_for_path(path, metadata) != TrustZone.CANONICAL:
        return False
    page = dict(metadata, path=path, page_type="project")
    return bool(context.is_active_canonical_page(page))


def _wiki_markdown_paths(wiki: Path) -> tuple[list[str], int, bool]:
    if not wiki.is_dir():
        return [], 0, False
    pending = [wiki]
    paths: list[str] = []
    entries_seen = 0
    truncated = False
    while pending:
        directory = pending.pop()
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError:
            continue
        child_dirs: list[Path] = []
        for entry in entries:
            entries_seen += 1
            if entries_seen > MAX_PROJECT_METADATA_ENTRIES:
                truncated = True
                pending.clear()
                break
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    child_dirs.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False) and entry.name.endswith(".md"):
                    paths.append(Path(entry.path).relative_to(wiki.parent).as_posix())
                    if len(paths) >= MAX_PROJECT_METADATA_FILES:
                        truncated = True
                        pending.clear()
                        break
            except OSError:
                continue
        pending.extend(reversed(child_dirs))
    return paths, len(paths), truncated


def _load_project_documents(
    context: ConnectionContext,
    candidates: list[tuple[str, dict[str, str]]],
) -> tuple[list[ProjectDocument], int]:
    projects: list[ProjectDocument] = []
    unavailable = 0
    for rel, metadata in candidates:
        try:
            target = context.safe_path(rel)
            with target.open("rb") as handle:
                raw = handle.read(MAX_PROJECT_DOCUMENT_BYTES + 1)
            if len(raw) > MAX_PROJECT_DOCUMENT_BYTES:
                unavailable += 1
                continue
        except (OSError, ValueError):
            unavailable += 1
            continue
        project = parse_project_document(rel, raw)
        if project is None or project.metadata != metadata:
            unavailable += 1
            continue
        if SENSITIVE_RE.search(project.document_text):
            unavailable += 1
            continue
        projects.append(project)
    return projects, unavailable


def _source_summary(source: SourceDocument) -> dict[str, Any]:
    result: dict[str, Any] = {
        "path": source.path,
        "title": source.title,
        "privacy": source.metadata.get("privacy", ""),
        "content_sha256": source.content_sha256,
        "document_sha256": source.document_sha256,
        "characters": len(source.content),
    }
    if source.summary_path:
        result["summary_path"] = source.summary_path
    if source.requested_path != source.path:
        result["requested_path"] = source.requested_path
    return result


def _snapshots_match(context: ConnectionContext, snapshots: dict[str, str]) -> bool:
    for rel, expected in snapshots.items():
        try:
            target = context.safe_path(rel)
            if rel.startswith("wiki/sources/"):
                with target.open("rb") as handle:
                    raw = handle.read(MAX_FRONTMATTER_BYTES + 1)
                text = raw.decode("utf-8")
                from .source_connections import _frontmatter_end

                end = _frontmatter_end(text)
                if end is None:
                    return False
                actual = hashlib.sha256(raw[:end]).hexdigest()
            else:
                if not target.is_file():
                    return False
                limit = (
                    MAX_SOURCE_DOCUMENT_BYTES
                    if rel.startswith("raw/sources/")
                    else MAX_PROJECT_DOCUMENT_BYTES
                )
                with target.open("rb") as handle:
                    raw = handle.read(limit + 1)
                if len(raw) > limit:
                    return False
                actual = hashlib.sha256(raw).hexdigest()
        except (OSError, UnicodeDecodeError, ValueError):
            return False
        if actual != expected:
            return False
    return True
