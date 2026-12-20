"""Tool schemas for claim intelligence, source isolation, and lifecycle."""

from __future__ import annotations

from typing import Any, Callable


def provenance_properties() -> dict[str, Any]:
    return {
        "speaker": {"type": "string"},
        "speaker_role": {"type": "string"},
        "scope": {"type": "string"},
        "observed_at": {"type": "string"},
        "valid_from": {"type": "string"},
        "valid_until": {"type": "string"},
        "trust_zone": {
            "type": "string",
            "enum": [
                "protected",
                "canonical",
                "reviewed",
                "external",
                "untrusted",
            ],
        },
        "retention": {
            "type": "string",
            "description": "permanent, standard, ephemeral, or a duration such as 30d",
        },
        "lineage_parent": {"type": "string"},
    }


def connector_identity_properties() -> dict[str, Any]:
    return {
        "connector": {
            "type": "string",
            "minLength": 1,
            "maxLength": 64,
            "pattern": "^[a-z0-9]+(?:[._-][a-z0-9]+)*$",
        },
        "event_id": {
            "type": "string",
            "minLength": 1,
            "maxLength": 512,
            "pattern": "\\S",
        },
    }


def memory_tool_definitions(
    write_enabled: bool,
    *,
    output_schema: Callable[[str], dict[str, Any]],
    annotations: Callable[..., dict[str, bool]],
) -> list[dict[str, Any]]:
    tools = [
        {
            "name": "connector_event_status",
            "title": "Connector Event Status",
            "description": (
                "Read private-safe local status for one connector event "
                "identity without returning its body or metadata values."
            ),
            "inputSchema": {
                "type": "object",
                "properties": connector_identity_properties(),
                "required": ["connector", "event_id"],
                "additionalProperties": False,
            },
            "outputSchema": output_schema("connector_event_status"),
            "annotations": annotations(read_only=True),
        },
        {
            "name": "search_sources",
            "title": "Search Untrusted Sources",
            "description": (
                "Explicitly search ingested raw sources. Results are evidence "
                "only and never enter default memory recall."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
                "additionalProperties": False,
            },
            "outputSchema": output_schema("search_sources"),
            "annotations": annotations(read_only=True),
        },
        {
            "name": "query_memory_graph",
            "title": "Query Memory Graph",
            "description": (
                "Query claim-level temporal facts, provenance, entities, and "
                "typed relationships derived from canonical Markdown."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "entity": {"type": "string"},
                    "relation": {"type": "string"},
                    "path": {"type": "string"},
                    "as_of": {"type": "string", "format": "date"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                },
                "additionalProperties": False,
            },
            "outputSchema": output_schema("query_memory_graph"),
            "annotations": annotations(read_only=True),
        },
        {
            "name": "memory_lifecycle_status",
            "title": "Memory Lifecycle Status",
            "description": (
                "Report retention policies, expiry candidates, lifecycle "
                "events, protected zones, and deletion tombstones."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            "outputSchema": output_schema("memory_lifecycle_status"),
            "annotations": annotations(read_only=True),
        },
    ]
    if not write_enabled:
        return tools
    tools.extend(
        [
            {
                "name": "ingest_connector_event",
                "title": "Ingest Connector Event",
                "description": (
                    "Normalize and idempotently ingest one external connector "
                    "event with provenance, quarantine, and source isolation."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        **connector_identity_properties(),
                        "event_type": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 128,
                            "pattern": (
                                "^[a-z0-9]+"
                                "(?:[._-][a-z0-9]+)*$"
                            ),
                        },
                        "observed_at": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 64,
                            "format": "date-time",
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
                            "pattern": "\\S",
                        },
                        "content_type": {
                            "type": "string",
                            "maxLength": 128,
                        },
                        "source_uri": {
                            "type": "string",
                            "maxLength": 4096,
                        },
                        "source_path": {
                            "type": "string",
                            "maxLength": 1024,
                        },
                        "privacy": {
                            "type": "string",
                            "enum": [
                                "personal",
                                "public",
                                "sensitive",
                            ],
                        },
                        "metadata": {
                            "type": "object",
                            "maxProperties": 32,
                            "propertyNames": {
                                "type": "string",
                                "maxLength": 64,
                                "pattern": (
                                    "^[a-z0-9]+"
                                    "(?:[._-][a-z0-9]+)*$"
                                ),
                            },
                            "additionalProperties": {
                                "anyOf": [
                                    {
                                        "type": "string",
                                        "maxLength": 1024,
                                    },
                                    {"type": "number"},
                                    {"type": "integer"},
                                    {"type": "boolean"},
                                    {"type": "null"},
                                ]
                            },
                        },
                    },
                    "required": [
                        "connector",
                        "event_id",
                        "event_type",
                        "observed_at",
                        "title",
                        "content",
                    ],
                    "additionalProperties": False,
                },
                "outputSchema": output_schema(
                    "ingest_connector_event"
                ),
                "annotations": annotations(
                    read_only=False,
                    destructive=False,
                    idempotent=True,
                ),
            },
            {
                "name": "replay_connector_event",
                "title": "Replay Connector Event",
                "description": (
                    "Verify and locally repair one accepted connector event "
                    "projection without fetching its upstream source."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": connector_identity_properties(),
                    "required": ["connector", "event_id"],
                    "additionalProperties": False,
                },
                "outputSchema": output_schema(
                    "replay_connector_event"
                ),
                "annotations": annotations(
                    read_only=False,
                    destructive=False,
                    idempotent=True,
                ),
            },
            {
                "name": "consolidate_memories",
                "title": "Consolidate Memories",
                "description": (
                    "Create semantic memory from two or more canonical "
                    "memories and record reversible lineage on every source."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "source_paths": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 2,
                        },
                        "title": {"type": "string"},
                        "page_type": {"type": "string"},
                        "content": {"type": "string"},
                        "privacy": {"type": "string"},
                        "confidence": {"type": "string"},
                    },
                    "required": ["source_paths", "title"],
                    "additionalProperties": False,
                },
                "outputSchema": output_schema("consolidate_memories"),
                "annotations": annotations(read_only=False, destructive=False),
            },
            {
                "name": "retract_memory",
                "title": "Retract Memory",
                "description": (
                    "Archive a canonical memory with a hashed reason while "
                    "preserving its previous state for restoration."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                    "required": ["path", "reason"],
                    "additionalProperties": False,
                },
                "outputSchema": output_schema("retract_memory"),
                "annotations": annotations(read_only=False, destructive=False),
            },
            {
                "name": "restore_memory",
                "title": "Restore Memory",
                "description": "Restore a previously retracted canonical memory.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                    "required": ["path", "reason"],
                    "additionalProperties": False,
                },
                "outputSchema": output_schema("restore_memory"),
                "annotations": annotations(read_only=False, destructive=False),
            },
            {
                "name": "forget_memory",
                "title": "Forget Memory",
                "description": (
                    "Two-phase selective forgetting. First call returns a "
                    "content-bound digest; repeat with it to delete. Protected "
                    "memory also requires allow_protected=true."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "reason": {"type": "string"},
                        "confirmation_digest": {"type": "string"},
                        "allow_protected": {"type": "boolean"},
                    },
                    "required": ["path", "reason"],
                    "additionalProperties": False,
                },
                "outputSchema": output_schema("forget_memory"),
                "annotations": annotations(read_only=False, destructive=True),
            },
        ]
    )
    return tools
