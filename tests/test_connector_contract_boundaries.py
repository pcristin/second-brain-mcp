"""Agreement tests between connector MCP schemas and runtime normalization."""

from __future__ import annotations

import unittest

from second_brain_mcp.connector_events import normalize_event
from second_brain_mcp.schema_validation import (
    SchemaValidationError,
    validate_schema,
)
from second_brain_mcp.tool_catalog import tool_definitions


class ConnectorContractBoundaryTests(unittest.TestCase):
    def setUp(self):
        tools = {
            tool["name"]: tool
            for tool in tool_definitions(write_enabled=True)
        }
        self.schema = tools["ingest_connector_event"]["inputSchema"]
        self.payload = {
            "connector": "gmail",
            "event_id": "message-1",
            "event_type": "message.received",
            "observed_at": "2026-07-20T18:00:00Z",
            "title": "Connector message",
            "content": "Durable external evidence.",
            "metadata": {},
        }

    def test_maximum_schema_metadata_string_is_runtime_valid(self):
        payload = {
            **self.payload,
            "metadata": {"note": "x" * 1024},
        }

        validate_schema(payload, self.schema)
        normalized = normalize_event(payload)

        self.assertEqual(len(normalized["metadata"]["note"]), 1024)

    def test_schema_rejects_whitespace_only_required_text(self):
        for field in ("event_id", "title", "content"):
            with self.subTest(field=field):
                payload = {**self.payload, field: " \t "}
                with self.assertRaises(SchemaValidationError):
                    validate_schema(payload, self.schema)
                with self.assertRaises(ValueError):
                    normalize_event(payload)


if __name__ == "__main__":
    unittest.main()
