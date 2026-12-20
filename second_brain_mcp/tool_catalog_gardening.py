"""Catalog definitions for provider-free gardening and source connection tools."""

from __future__ import annotations

from typing import Any, Callable

from .tool_contracts_gardening import GARDEN_PROPOSAL_SCHEMA


def gardening_tool_definitions(
    write_enabled: bool,
    *,
    output_schema: Callable[[str], dict[str, Any]],
    annotations: Callable[..., dict[str, bool]],
) -> list[dict[str, Any]]:
    """Build read-only preview tools and the separately write-gated apply tool."""

    tools = [
        {
            "name": "garden_memory",
            "title": "Preview Memory Gardening",
            "description": (
                "Preview up to five deterministic, cited cleanup proposals from the "
                "local review queue and canonical memory. This read-only tool does not "
                "change pages or resolve reviews."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "maxLength": 500},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 5},
                    "cursor": {"type": "string", "maxLength": 2048},
                },
                "additionalProperties": False,
            },
            "outputSchema": output_schema("garden_memory"),
            "annotations": annotations(read_only=True),
        },
        {
            "name": "connect_source_to_projects",
            "title": "Suggest Source Connections",
            "description": (
                "Read a retained source and eligible project pages; return cited "
                "connection proposals only. Matching uses at least two meaningful "
                "terms, or an exact path-qualified link in the source: "
                "[[wiki/projects/<path>.md|<exact project title>]]. A plain name "
                "is not a one-term match. Save accepted content only through the "
                "existing explicit review and promotion flow."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "source_path": {
                        "type": "string",
                        "minLength": 16,
                        "maxLength": 512,
                        "pattern": "^(raw/sources|wiki/sources)/.+\\.md$",
                    },
                    "project_paths": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "minLength": 7,
                            "maxLength": 512,
                            "pattern": "^wiki/.+\\.md$",
                        },
                        "maxItems": 20,
                    },
                    "limit": {"type": "integer", "minimum": 1, "maximum": 5},
                },
                "required": ["source_path"],
                "additionalProperties": False,
            },
            "outputSchema": output_schema("connect_source_to_projects"),
            "annotations": annotations(read_only=True),
        },
    ]
    if write_enabled:
        tools.append(
            {
                "name": "apply_gardening",
                "title": "Apply Selected Gardening Proposals",
                "description": (
                    "Apply one to five exact proposals returned by garden_memory. "
                    "The server revalidates proposal identity, evidence, target hashes, "
                    "and overlapping targets before committing recoverable operations; "
                    "results contain separate operation and undo IDs."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "operation_id": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 48,
                            "pattern": "^[A-Za-z0-9_-]{1,48}$",
                        },
                        "proposals": {
                            "type": "array",
                            "items": GARDEN_PROPOSAL_SCHEMA,
                            "minItems": 1,
                            "maxItems": 5,
                        },
                    },
                    "required": ["operation_id", "proposals"],
                    "additionalProperties": False,
                },
                "outputSchema": output_schema("apply_gardening"),
                "annotations": annotations(read_only=False, destructive=True),
            }
        )
    return tools
