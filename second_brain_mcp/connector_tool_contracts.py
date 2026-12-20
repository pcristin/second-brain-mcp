"""Typed MCP output contracts for connector event tools."""

from __future__ import annotations

from typing import Any


def _strict(
    properties: dict[str, Any],
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


STRING = {"type": "string"}
OBJECT = {"type": "object"}
EVENT_KEY = {
    "type": "string",
    "pattern": "^[0-9a-f]{64}$",
}
PAYLOAD_HASH = {
    "type": "string",
    "pattern": "^sha256:[0-9a-f]{64}$",
}


INGEST_CONNECTOR_EVENT_SCHEMA = _strict(
    {
        "event_key": EVENT_KEY,
        "connector": STRING,
        "event_id": STRING,
        "payload_hash": PAYLOAD_HASH,
        "outcome": {
            "type": "string",
            "enum": ["accepted", "duplicate", "quarantined"],
        },
        "quarantine_reason": STRING,
        "event_path": STRING,
        "raw_path": STRING,
        "summary_path": STRING,
        "commit": OBJECT,
        "embedding_refresh": OBJECT,
    }
)


CONNECTOR_EVENT_STATUS_SCHEMA = _strict(
    {
        "found": {"type": "boolean"},
        "schema_version": {"type": "string", "enum": ["1"]},
        "projection_version": {"type": "string", "enum": ["1"]},
        "status": {
            "type": "string",
            "enum": ["accepted", "quarantined", "missing"],
        },
        "connector": STRING,
        "event_id": STRING,
        "event_key": EVENT_KEY,
        "payload_hash": {
            "type": "string",
            "pattern": "^(|sha256:[0-9a-f]{64})$",
        },
        "received_at": STRING,
        "observed_at": STRING,
        "event_path": STRING,
        "raw_path": STRING,
        "summary_path": STRING,
        "quarantine_reason": STRING,
    }
)


REPLAY_CONNECTOR_EVENT_SCHEMA = _strict(
    {
        "event_key": EVENT_KEY,
        "connector": STRING,
        "event_id": STRING,
        "outcome": {
            "type": "string",
            "enum": [
                "already_applied",
                "not_replayable",
                "replayed",
            ],
        },
        "reason": STRING,
        "event_path": STRING,
        "raw_path": STRING,
        "summary_path": STRING,
        "commit": OBJECT,
        "embedding_refresh": OBJECT,
    }
)
