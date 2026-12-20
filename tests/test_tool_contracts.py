from __future__ import annotations

import unittest

from second_brain_mcp.tool_catalog import tool_definitions


LIST_TOOLS = {
    "search_wiki",
    "search_sources",
    "list_recent",
    "lint_vault",
    "semantic_search_wiki",
}


class ToolContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tools = {
            tool["name"]: tool
            for tool in tool_definitions(
                write_enabled=True,
                openai_enabled=True,
            )
        }

    def test_every_schema_has_a_strict_object_root(self) -> None:
        self.assertEqual(len(self.tools), 61)
        for name, tool in self.tools.items():
            with self.subTest(tool=name, schema="input"):
                self.assertEqual(tool["inputSchema"]["type"], "object")
            with self.subTest(tool=name, schema="output"):
                schema = tool["outputSchema"]
                self.assertEqual(schema["type"], "object")
                self.assertFalse(schema["additionalProperties"])
                self.assertTrue(schema["properties"])
                self.assertTrue(schema["required"])

    def test_list_tools_use_an_items_envelope(self) -> None:
        for name in LIST_TOOLS:
            with self.subTest(tool=name):
                schema = self.tools[name]["outputSchema"]
                self.assertEqual(schema["required"], ["items"])
                self.assertEqual(
                    schema["properties"]["items"]["type"],
                    "array",
                )

    def test_recall_context_accepts_additive_temporal_inputs_and_outputs(self) -> None:
        tool = self.tools["recall_context"]
        self.assertIn("scope", tool["inputSchema"]["properties"])
        self.assertIn("as_of", tool["inputSchema"]["properties"])
        for field in ("scope", "temporal_as_of", "conflicts", "temporal_warnings"):
            self.assertIn(field, tool["outputSchema"]["properties"])

    def test_read_page_uses_a_content_envelope(self) -> None:
        schema = self.tools["read_page"]["outputSchema"]

        self.assertEqual(schema["required"], ["content", "content_sha256"])
        self.assertEqual(
            schema["properties"]["content"],
            {"type": "string"},
        )
        self.assertEqual(
            schema["properties"]["content_sha256"],
            {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        )

    def test_review_mutations_accept_server_issued_identity(self) -> None:
        for name in ("resolve_review", "promote_review_to_memory"):
            with self.subTest(tool=name):
                schema = self.tools[name]["inputSchema"]
                self.assertEqual(
                    schema["properties"]["review_id"],
                    {"type": "string", "pattern": "^[0-9a-f]{16}$"},
                )
                self.assertIn("title", schema["required"])
                self.assertIn("review_id", schema["required"])

    def test_list_reviews_supports_bounded_queue_filters(self) -> None:
        schema = self.tools["list_reviews"]["inputSchema"]

        self.assertEqual(
            set(schema["properties"]),
            {"review_id", "status", "limit", "include_raw", "cursor"},
        )
        self.assertEqual(schema["properties"]["cursor"], {"type": "string"})
        self.assertEqual(schema["properties"]["status"]["enum"], ["all", "resolved", "unresolved"])

        output = self.tools["list_reviews"]["outputSchema"]
        self.assertEqual(
            set(output["required"]),
            {"inbox", "resolved", "items", "total", "next_cursor", "queue_fingerprint", "status"},
        )
        self.assertEqual(output["properties"]["total"], {"type": "integer", "minimum": 0})
        self.assertEqual(
            output["properties"]["status"],
            {"type": "string", "enum": ["ok", "stale_cursor"]},
        )

    def test_object_contracts_name_stable_top_level_fields(self) -> None:
        expected_required = {
            "list_reviews": {
                "inbox", "resolved", "items", "total", "next_cursor",
                "queue_fingerprint", "status",
            },
            "embedding_status": {
                "openai_enabled",
                "model",
                "dimensions",
                "lineage",
                "incompatible_cache_entries",
                "pending_embeddings",
            },
            "reindex_embeddings": {
                "indexed",
                "lineage",
                "remaining",
            },
            "reindex_pending_embeddings": {
                "indexed",
                "lineage",
                "remaining",
            },
            "health_status": {
                "ok",
                "status",
                "available",
                "reasons",
                "service",
                "retrieval",
                "vectors",
            },
            "metrics_status": {
                "current_release",
                "historical",
                "slo",
            },
            "rebuild_retrieval_index": {
                "documents",
                "chunks",
                "cache_path",
            },
            "recall_context": {
                "query",
                "mode_used",
                "recommended_context",
                "degraded",
            },
            "answer_context": {
                "query",
                "status",
                "answer",
                "citations",
            },
            "query_memory_graph": {
                "claims",
                "relationships",
                "coverage",
            },
            "memory_lifecycle_status": {
                "retention",
                "expiry_candidates",
                "tombstones",
            },
            "ingest_connector_event": {
                "event_key",
                "connector",
                "event_id",
                "payload_hash",
                "outcome",
                "quarantine_reason",
                "event_path",
                "raw_path",
                "summary_path",
                "commit",
                "embedding_refresh",
            },
            "connector_event_status": {
                "found",
                "schema_version",
                "projection_version",
                "status",
                "event_key",
                "event_path",
            },
            "replay_connector_event": {
                "event_key",
                "connector",
                "event_id",
                "outcome",
                "reason",
                "commit",
                "embedding_refresh",
            },
        }
        for name, required in expected_required.items():
            with self.subTest(tool=name):
                schema = self.tools[name]["outputSchema"]
                self.assertTrue(
                    required.issubset(set(schema["required"]))
                )

    def test_connector_tool_inputs_and_annotations_are_bounded(self) -> None:
        ingest = self.tools["ingest_connector_event"]
        status = self.tools["connector_event_status"]
        replay = self.tools["replay_connector_event"]

        self.assertEqual(
            set(ingest["inputSchema"]["required"]),
            {
                "connector",
                "event_id",
                "event_type",
                "observed_at",
                "title",
                "content",
            },
        )
        self.assertFalse(
            ingest["inputSchema"]["additionalProperties"]
        )
        properties = ingest["inputSchema"]["properties"]
        self.assertIn("pattern", properties["connector"])
        self.assertIn("pattern", properties["event_type"])
        self.assertEqual(
            properties["observed_at"]["format"],
            "date-time",
        )
        self.assertEqual(properties["metadata"]["maxProperties"], 32)
        self.assertEqual(
            properties["metadata"]["propertyNames"]["maxLength"],
            64,
        )
        self.assertEqual(
            ingest["outputSchema"]["properties"]["outcome"]["enum"],
            ["accepted", "duplicate", "quarantined"],
        )
        self.assertEqual(
            status["outputSchema"]["properties"]["status"]["enum"],
            ["accepted", "quarantined", "missing"],
        )
        self.assertFalse(ingest["annotations"]["readOnlyHint"])
        self.assertTrue(status["annotations"]["readOnlyHint"])
        self.assertFalse(replay["annotations"]["readOnlyHint"])


if __name__ == "__main__":
    unittest.main()
