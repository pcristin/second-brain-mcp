"""Vault-side snapshots and bounded read-only source/project connections."""

from __future__ import annotations

import json
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Callable

from .connection_context import ConnectionContext

from .vault_connection_support import (
    _load_project_documents,
    _load_source,
    _project_candidates,
    _snapshots_match,
    _source_summary,
    _validate_project_paths,
    _validate_source_path,
)
from .source_connections import (
    ProjectDocument,
    SourceDocument,
    TextPassage,
    connection_reason,
    make_citation,
    match_details,
    meaningful_terms,
    named_entities,
    select_project_excerpt,
    select_source_passages,
)


MAX_CONNECTIONS = 5
MAX_MCP_WIRE_BYTES = 1024 * 1024
MCP_ENVELOPE_ALLOWANCE = 8192


class ConnectionService:
    """Bounded connection suggestions with no write or provider capability."""

    def __init__(self, *, root: Path,
                 read_snapshot: Callable[[], AbstractContextManager[int]],
                 safe_path: Callable[[str], Path],
                 is_active_canonical_page: Callable[[dict[str, Any]], bool]):
        self.context = ConnectionContext(root, safe_path, is_active_canonical_page)
        self.read_snapshot = read_snapshot

    def connect_source_to_projects(
        self,
        source_path: str,
        project_paths: list[str] | None = None,
        limit: int = 5,
    ) -> dict[str, Any]:
        """Return deterministic, cited suggestions without changing vault state."""

        source_request = _validate_source_path(source_path)
        explicit = _validate_project_paths(project_paths)
        result_limit = _validate_limit(limit)
        with self.read_snapshot() as generation:
            source, source_status, source_header = _load_source(self.context, source_request)
            if source_status:
                return _empty_result(source_status, source_request)
            assert source is not None
            candidates, stats = _project_candidates(self.context, explicit, source.content)
            projects, unreadable = _load_project_documents(self.context, candidates)
            snapshots = {source.path: source.document_sha256}
            if source_header:
                snapshots[source_header[0]] = source_header[1]
            snapshots.update(
                (project.path, project.document_sha256) for project in projects
            )

        source_terms = meaningful_terms(source.content)
        source_entities = named_entities(source.content)
        evidence_projects = [
            _ProjectEvidence(
                project,
                select_project_excerpt(project, source_terms, source_entities),
            )
            for project in projects
        ]
        passages, analyzed_chars, full_coverage = select_source_passages(
            source.content,
            (evidence.excerpt.text for evidence in evidence_projects),
            project_identities=[
                (evidence.document.path, evidence.document.title)
                for evidence in evidence_projects
            ],
        )
        connections = _build_connections(source, passages, evidence_projects)
        connections = connections[:result_limit]
        coverage = {
            "mode": "full" if full_coverage else "selected_passages",
            "analyzed_chars": analyzed_chars,
            "total_chars": len(source.content),
            "source_passage_candidates": _passage_count(source.content),
            "source_passages_selected": len(passages),
            "project_candidates": stats["candidate_count"],
            "project_summaries_considered": len(projects),
            "project_candidates_omitted": max(
                0, stats["candidate_count"] - len(projects)
            ),
            "project_pages_excluded": stats["excluded_count"],
            "metadata_files_scanned": stats["scanned_files"],
            "metadata_scan_truncated": stats["truncated"],
        }
        warnings = list(stats["warnings"])
        if unreadable:
            warnings.append("project_documents_unavailable")
        status = "no_projects" if not projects else "ok"
        result = {
            "status": status,
            "source": _source_summary(source),
            "connections": connections,
            "coverage": coverage,
            "warnings": sorted(set(warnings)),
        }

        with self.read_snapshot() as current_generation:
            if current_generation != generation or not _snapshots_match(self.context, snapshots):
                return _empty_result("source_changed", source_request)
            return _fit_mcp_wire(result)


class _ProjectEvidence:
    __slots__ = ("document", "excerpt")

    def __init__(self, document: ProjectDocument, excerpt: TextPassage) -> None:
        self.document = document
        self.excerpt = excerpt


def _build_connections(
    source: SourceDocument,
    passages: list[TextPassage],
    projects: list[_ProjectEvidence],
) -> list[dict[str, Any]]:
    results: list[tuple[int, str, dict[str, Any]]] = []
    for evidence in projects:
        matches = []
        for passage in passages:
            terms, entities = match_details(
                passage.text,
                evidence.excerpt.text,
                project_path=evidence.document.path,
                project_title=evidence.document.title,
            )
            if terms or entities:
                matches.append((len(terms) + len(entities) * 4, passage, terms, entities))
        if not matches:
            continue
        score, passage, terms, entities = max(
            matches, key=lambda item: (item[0], -item[1].start)
        )
        source_citation = make_citation(
            path=source.path,
            document_text=source.document_text,
            document_sha256=source.document_sha256,
            start=source.content_offset + passage.start,
            end=source.content_offset + passage.end,
            content_sha256=source.content_sha256,
        )
        project = evidence.document
        project_citation = make_citation(
            path=project.path,
            document_text=project.document_text,
            document_sha256=project.document_sha256,
            start=evidence.excerpt.start,
            end=evidence.excerpt.end,
        )
        connection = {
            "project_path": project.path,
            "reason": connection_reason(
                terms, entities, passage.text, evidence.excerpt.text
            ),
            "source_citations": [source_citation],
            "project_citations": [project_citation],
            "confidence": "medium",
            "proposal_only": True,
        }
        results.append((score, project.path, connection))
    results.sort(key=lambda row: (-row[0], row[1]))
    return [row[2] for row in results]


def _fit_mcp_wire(result: dict[str, Any]) -> dict[str, Any]:
    omitted = 0
    while _mcp_wire_size(result) > MAX_MCP_WIRE_BYTES:
        if not result["connections"]:
            break
        result["connections"].pop()
        omitted += 1
    if omitted:
        result["warnings"] = sorted(set(result["warnings"] + ["connections_omitted_for_transport"]))
        result["coverage"]["connections_omitted_for_transport"] = omitted
    if _mcp_wire_size(result) > MAX_MCP_WIRE_BYTES:
        return _empty_result("source_integrity_mismatch", str(result["source"].get("path", "")))
    return result


def _mcp_wire_size(result: dict[str, Any]) -> int:
    text_content = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2)
    envelope = {
        "jsonrpc": "2.0",
        "id": "source-connection-budget",
        "result": {
            "content": [{"type": "text", "text": text_content}],
            "structuredContent": result,
        },
    }
    wire = json.dumps(envelope, ensure_ascii=True, separators=(",", ":"))
    return len(wire.encode("ascii")) + MCP_ENVELOPE_ALLOWANCE


def _empty_coverage() -> dict[str, Any]:
    return {
        "mode": "selected_passages",
        "analyzed_chars": 0,
        "total_chars": 0,
        "source_passage_candidates": 0,
        "source_passages_selected": 0,
        "project_candidates": 0,
        "project_summaries_considered": 0,
        "project_candidates_omitted": 0,
        "project_pages_excluded": 0,
        "metadata_files_scanned": 0,
        "metadata_scan_truncated": False,
    }


def _empty_result(status: str, path: str) -> dict[str, Any]:
    return {
        "status": status,
        "source": {"path": path},
        "connections": [],
        "coverage": _empty_coverage(),
        "warnings": [status],
    }


def _validate_limit(limit: Any) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_CONNECTIONS:
        raise ValueError("limit must be between 1 and 5")
    return limit


def _passage_count(content: str) -> int:
    from .source_connections import MAX_SOURCE_PASSAGE_CHARS, split_passages

    return len(split_passages(content, MAX_SOURCE_PASSAGE_CHARS))
