"""Strict MCP wire contracts for gardening and source connections."""

from __future__ import annotations

from typing import Any


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _array(items: dict[str, Any], **bounds: Any) -> dict[str, Any]:
    return {"type": "array", "items": items, **bounds}


SHA256 = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
CANONICAL_PATH = {
    "type": "string",
    "minLength": 7,
    "maxLength": 512,
    "pattern": "^wiki/.+\\.md$",
}
GARDEN_TARGET_PATH = {
    "type": "string",
    "minLength": 7,
    "maxLength": 512,
    "pattern": "^(?:wiki/.+\\.md|reviews/(?:inbox|resolved)\\.md)$",
}
SOURCE_PATH = {
    "type": "string",
    "minLength": 16,
    "maxLength": 512,
    "pattern": "^(raw/sources|wiki/sources)/.+\\.md$",
}

GARDEN_EVIDENCE_SCHEMA = _object(
    {
        "role": {"type": "string"},
        "path": {"type": "string", "maxLength": 512},
        "content_sha256": SHA256,
        "line_start": {"type": "integer", "minimum": 1},
        "line_end": {"type": "integer", "minimum": 1},
        "excerpt": {"type": "string", "maxLength": 240},
        "excerpt_sha256": SHA256,
        "review_id": {"type": "string", "pattern": "^[0-9a-f]{16}$"},
        "source_date": {"type": "string", "maxLength": 64},
        "source_date_field": {"type": "string", "maxLength": 64},
        "normalized_body_sha256": SHA256,
    },
    [
        "role",
        "path",
        "content_sha256",
        "line_start",
        "line_end",
        "excerpt",
        "excerpt_sha256",
    ],
)

GARDEN_ANCHOR_SCHEMA = _object(
    {
        "review_id": {"type": "string", "pattern": "^[0-9a-f]{16}$"},
        "line_start": {"type": "integer", "minimum": 1},
        "line_end": {"type": "integer", "minimum": 1},
        "append": {"type": "boolean"},
    },
    ["review_id", "line_start", "line_end"],
)


def _source_citation_schema() -> dict[str, Any]:
    return _object(
        {
            "path": {"type": "string", "maxLength": 512},
            "document_sha256": SHA256,
            "line_start": {"type": "integer", "minimum": 1},
            "line_end": {"type": "integer", "minimum": 1},
            "char_start": {"type": "integer", "minimum": 0},
            "char_end": {"type": "integer", "minimum": 0},
            "text": {"type": "string", "maxLength": 2000},
            "excerpt_sha256": SHA256,
            "content_sha256": SHA256,
        },
        ["path", "document_sha256", "line_start", "line_end", "char_start", "char_end", "text", "excerpt_sha256"],
    )

GARDEN_PROPOSAL_SCHEMA = _object(
    {
        "proposal_id": SHA256,
        "kind": {
            "type": "string",
            "enum": ["resolve_review", "consolidate", "archive_completed"],
        },
        "targets": _array(GARDEN_TARGET_PATH, minItems=1, maxItems=20),
        "expected_hashes": {
            "type": "object",
            "propertyNames": GARDEN_TARGET_PATH,
            "additionalProperties": {
                "type": ["string", "null"],
                "pattern": "^[0-9a-f]{64}$",
            },
            "maxProperties": 20,
        },
        "evidence": _array(GARDEN_EVIDENCE_SCHEMA, maxItems=1000),
        "reason": {"type": "string", "minLength": 1, "maxLength": 500},
        "confidence": {"type": "string", "enum": ["high"]},
        "before": {
            "type": "object",
            "propertyNames": GARDEN_TARGET_PATH,
            "additionalProperties": {"type": "string", "maxLength": 262144},
            "maxProperties": 20,
        },
        "after": {
            "type": "object",
            "propertyNames": GARDEN_TARGET_PATH,
            "additionalProperties": {"type": "string", "maxLength": 262144},
            "maxProperties": 20,
        },
        "preview_mode": {"type": "string", "enum": ["full_files", "review_segments"]},
        "preview_anchors": {
            "type": "object",
            "propertyNames": GARDEN_TARGET_PATH,
            "additionalProperties": GARDEN_ANCHOR_SCHEMA,
            "maxProperties": 20,
        },
        "payload_hash": SHA256,
        "source_date": {"type": "string", "maxLength": 64},
    },
    [
        "proposal_id",
        "kind",
        "targets",
        "expected_hashes",
        "evidence",
        "reason",
        "confidence",
        "before",
        "after",
        "preview_mode",
        "preview_anchors",
        "payload_hash",
    ],
)

GARDENING_OUTPUT_SCHEMAS = {
    "garden_memory": _object(
        {
            "proposals": _array(GARDEN_PROPOSAL_SCHEMA, maxItems=5),
            "scanned": _object(
                {
                    "documents": {"type": "integer", "minimum": 0},
                    "reviews": {"type": "integer", "minimum": 0},
                    "review_pages": {"type": "integer", "minimum": 0},
                },
                ["documents", "reviews", "review_pages"],
            ),
            "total_candidates": {"type": "integer", "minimum": 0},
            "next_cursor": {"type": "string", "maxLength": 2048},
            "snapshot_hash": {"type": "string", "pattern": "^(?:[0-9a-f]{64})?$"},
            "warnings": _array({"type": "string", "maxLength": 80}, maxItems=40),
        },
        ["proposals", "scanned", "total_candidates", "next_cursor", "snapshot_hash", "warnings"],
    ),
    "apply_gardening": _object(
        {
            "items": _array(
                _object(
                    {
                        "proposal_id": SHA256,
                        "operation_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,50}$"},
                        "undo_id": {"type": "string", "pattern": "^(?:[A-Za-z0-9_-]{1,55})?$"},
                        "outcome": {"type": "string", "enum": ["applied", "already_applied", "conflict"]},
                        "changed_paths": _array({"type": "string", "maxLength": 512}, maxItems=20),
                        "commit": {"type": ["string", "null"], "pattern": "^[0-9a-f]{40,64}$"},
                        "conflicts": _array(
                            _object(
                                {"path": {"type": "string", "maxLength": 512}, "reason": {"type": "string", "maxLength": 80}},
                                ["path", "reason"],
                            ),
                            maxItems=20,
                        ),
                    },
                    ["proposal_id", "operation_id", "undo_id", "outcome", "changed_paths", "commit", "conflicts"],
                ),
                maxItems=5,
            )
        },
        ["items"],
    ),
    "connect_source_to_projects": _object(
        {
            "status": {"type": "string", "maxLength": 64},
            "source": _object(
                {
                    "path": {"type": "string", "maxLength": 512},
                    "title": {"type": "string", "maxLength": 512},
                    "privacy": {"type": "string", "enum": ["personal", "public"]},
                    "content_sha256": SHA256,
                    "document_sha256": SHA256,
                    "characters": {"type": "integer", "minimum": 0},
                    "summary_path": {"type": "string", "maxLength": 512},
                    "requested_path": {"type": "string", "maxLength": 512},
                },
                ["path"],
            ),
            "connections": _array(
                _object(
                    {
                        "project_path": CANONICAL_PATH,
                        "reason": {"type": "string", "maxLength": 500},
                        "source_citations": _array(_source_citation_schema(), maxItems=1),
                        "project_citations": _array(_source_citation_schema(), maxItems=1),
                        "confidence": {"type": "string", "enum": ["medium"]},
                        "proposal_only": {"type": "boolean", "enum": [True]},
                    },
                    ["project_path", "reason", "source_citations", "project_citations", "confidence", "proposal_only"],
                ),
                maxItems=5,
            ),
            "coverage": _object(
                {
                    "mode": {"type": "string", "enum": ["full", "selected_passages"]},
                    "analyzed_chars": {"type": "integer", "minimum": 0},
                    "total_chars": {"type": "integer", "minimum": 0},
                    "source_passage_candidates": {"type": "integer", "minimum": 0},
                    "source_passages_selected": {"type": "integer", "minimum": 0},
                    "project_candidates": {"type": "integer", "minimum": 0},
                    "project_summaries_considered": {"type": "integer", "minimum": 0},
                    "project_candidates_omitted": {"type": "integer", "minimum": 0},
                    "project_pages_excluded": {"type": "integer", "minimum": 0},
                    "metadata_files_scanned": {"type": "integer", "minimum": 0},
                    "metadata_scan_truncated": {"type": "boolean"},
                    "connections_omitted_for_transport": {"type": "integer", "minimum": 1},
                },
                ["mode", "analyzed_chars", "total_chars", "source_passage_candidates", "source_passages_selected", "project_candidates", "project_summaries_considered", "project_candidates_omitted", "project_pages_excluded", "metadata_files_scanned", "metadata_scan_truncated"],
            ),
            "warnings": _array({"type": "string", "maxLength": 80}, maxItems=40),
        },
        ["status", "source", "connections", "coverage", "warnings"],
    ),
}


CONNECTION_GUIDANCE_SCHEMA = _object(
    {
        "tool": {"type": "string", "enum": ["connect_source_to_projects"]},
        "source_path": SOURCE_PATH,
    },
    ["tool", "source_path"],
)
