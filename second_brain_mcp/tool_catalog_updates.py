"""MCP catalog contracts for temporal updates and project briefings."""

from __future__ import annotations

from typing import Any, Callable
from .update_progress import PROGRESS


def update_tool_definitions(
    write_enabled: bool,
    *,
    output_schema: Callable[[str], dict[str, Any]],
    annotations: Callable[..., dict[str, bool]],
) -> list[dict[str, Any]]:
    """Return the current-memory read tool and write-gated mutation tools."""

    tools = [
        {
            "name": "project_briefing",
            "title": "Project Briefing",
            "description": (
                "Read a citation-grounded current or historical project briefing. "
                "evidence_overview contains bounded unverified source excerpts for inspection, not established current facts. "
                "verification.diagnostics explains existing withholding gates and batch scores; "
                "reported contradictions are batch-level provider judgments, not identified counterexamples. "
                "Read-only. When enabled, Jev verifies current decisions and actions through an external provider within the shared budget."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 512,
                    },
                    "since": {"type": "string", "maxLength": 64},
                    "as_of": {"type": "string", "maxLength": 64},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                "required": ["project"],
                "additionalProperties": False,
            },
            "outputSchema": output_schema("project_briefing"),
            "annotations": annotations(read_only=True, open_world=True),
        }
    ]
    if not write_enabled:
        return tools

    canonical_path = {
        "type": "string",
        "minLength": 7,
        "maxLength": 1024,
        "pattern": "^wiki/.+\\.md$",
    }
    tools.extend(
        [
            {
                "name": "update_memory",
                "title": "Update Memory",
                "description": (
                    "Replace eligible wiki pages while preserving temporal and operation history. "
                    "First use read_page to check scope, type, trust_zone and content_sha256. "
                    "A goal, person or other protected page blocks the entire update. "
                    "Do not retry protected_predecessor or create a duplicate. "
                    "allow_cross_scope never overrides protection. Metadata is inherited by default. "
                    "On a single eligible page pass status and observed_at explicitly for verified progress. "
                    "Append evidence URLs with additional_sources. Preserve original attribution."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "operation_id": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 64,
                            "pattern": "^[A-Za-z0-9_-]{1,64}$",
                        },
                        "previous_paths": {
                            "type": "array",
                            "items": canonical_path,
                            "minItems": 1,
                            "maxItems": 20,
                        },
                        "expected_hashes": {
                            "type": "object",
                            "propertyNames": canonical_path,
                            "maxProperties": 20,
                            "additionalProperties": {
                                "type": "string",
                                "pattern": "^[0-9a-f]{64}$",
                            },
                        },
                        "title": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 120,
                            "pattern": "\\S",
                        },
                        "content": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 20000,
                        },
                        "reason": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 500,
                            "pattern": "\\S",
                        },
                        "scope": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 500,
                            "pattern": "\\S",
                        },
                        "effective_at": {
                            "type": "string",
                            "minLength": 10,
                            "maxLength": 64,
                            "pattern": "^\\d{4}-\\d{2}-\\d{2}(?:T.*)?$",
                        },
                        "allow_cross_scope": {"type": "boolean"},
                        "status": {"type": "string", "enum": list(PROGRESS)},
                        "observed_at": {"type": "string", "minLength": 10, "maxLength": 64},
                        "additional_sources": {
                            "type": "array", "maxItems": 20,
                            "items": {"type": "string", "minLength": 1, "maxLength": 2048},
                            "description": "Add HTTP(S) evidence URLs without credentials, queries or fragments.",
                        },
                    },
                    "required": [
                        "operation_id",
                        "previous_paths",
                        "expected_hashes",
                        "title",
                        "content",
                        "reason",
                        "scope",
                        "effective_at",
                    ],
                    "additionalProperties": False,
                },
                "outputSchema": output_schema("update_memory"),
                "annotations": annotations(read_only=False, destructive=True),
            },
            {
                "name": "undo_memory_operation",
                "title": "Undo Memory Operation",
                "description": (
                    "Restore the exact preimage of a committed memory operation "
                    "when its postimage is unchanged."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "operation_id": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 64,
                            "pattern": "^[A-Za-z0-9_-]{1,64}$",
                        },
                        "undo_id": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 64,
                            "pattern": "^[A-Za-z0-9_-]{1,64}$",
                        },
                        "reason": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 500,
                            "pattern": "\\S",
                        },
                    },
                    "required": ["operation_id", "undo_id", "reason"],
                    "additionalProperties": False,
                },
                "outputSchema": output_schema("undo_memory_operation"),
                "annotations": annotations(read_only=False, destructive=True),
            },
        ]
    )
    return tools
