"""Runtime validation tests for MCP tool input and structured output."""

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class McpContractRuntimeTests(VaultTestCase):
    def test_unknown_tool_remains_sanitized_executor_error(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor, UnknownToolError

        _temp_dir, root = self.make_root()

        with self.assertRaisesRegex(UnknownToolError, "^invalid params$"):
            ToolExecutor(Vault(root)).execute("not_a_real_tool", {})

    def test_invalid_arguments_are_tool_errors_before_handler(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        class CountingVault(Vault):
            search_calls = 0

            def search_wiki(self, query):
                self.search_calls += 1
                return super().search_wiki(query)

        _temp_dir, root = self.make_root()
        vault = CountingVault(root)
        executor = ToolExecutor(vault)
        invalid_calls = [
            (
                "search_wiki",
                {"query": "memory", "unexpected": True},
                "additional property",
            ),
            ("search_wiki", {"query": 7}, "expected string"),
            ("list_recent", {"limit": 0}, "less than 1"),
            (
                "recall_context",
                {"query": "memory", "mode": "slow"},
                "not in enum",
            ),
        ]

        for name, arguments, message in invalid_calls:
            with self.subTest(tool=name, arguments=arguments):
                result = executor.execute(name, arguments)
                self.assertTrue(result.is_error)
                text = result.content[0]["text"]
                self.assertIn("invalid tool arguments", text)
                self.assertIn(message, text)

        self.assertEqual(vault.search_calls, 0)

    def test_malformed_nested_gardening_input_fails_before_mutation(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        class CountingVault(Vault):
            apply_calls = 0

            def apply_gardening(self, **_arguments):
                self.apply_calls += 1
                return {"items": []}

        _temp_dir, root = self.make_root()
        vault = CountingVault(root, write_enabled=True)
        result = ToolExecutor(vault).execute(
            "apply_gardening",
            {
                "operation_id": "nested-schema",
                "proposals": [
                    {"proposal_id": "0" * 64, "unexpected": "reject before handler"}
                ],
            },
        )

        self.assertTrue(result.is_error)
        self.assertIn("invalid tool arguments", result.content[0]["text"])
        self.assertEqual(vault.apply_calls, 0)

    def test_invalid_output_is_sanitized_tool_error(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        class InvalidHealthVault(Vault):
            def health_status(self):
                return {
                    "ok": True,
                    "private_result": "must not cross the boundary",
                }

        _temp_dir, root = self.make_root()
        result = ToolExecutor(InvalidHealthVault(root)).execute(
            "health_status", {}
        )

        self.assertTrue(result.is_error)
        self.assertIn(
            "invalid structured output",
            result.content[0]["text"],
        )
        self.assertNotIn("private_result", str(result.to_wire()))
        self.assertNotIn("must not cross", str(result.to_wire()))

    def test_project_briefing_rejects_private_output_fields(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        class LeakyBriefingVault(Vault):
            def project_briefing(self, **arguments):
                result = super().project_briefing(**arguments)
                result["private_history"] = "raw/memory-operations/manifest.json"
                return result

        _temp_dir, root = self.make_root()
        result = ToolExecutor(LeakyBriefingVault(root)).execute(
            "project_briefing",
            {"project": "missing-project"},
        )

        self.assertTrue(result.is_error)
        self.assertIsNone(result.structured_content)
        self.assertNotIn("private_history", str(result.to_wire()))
        self.assertNotIn("raw/memory-operations", str(result.to_wire()))

    def test_missing_review_promotion_returns_safe_actionable_error(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        _temp_dir, root = self.make_root()
        result = ToolExecutor(Vault(root, write_enabled=True)).execute(
            "promote_review_to_memory",
            {
                "title": "Missing Review",
                "review_id": "0" * 16,
            },
        )

        self.assertTrue(result.is_error)
        self.assertIsNone(result.structured_content)
        self.assertEqual(result.content[0]["text"], "invalid tool arguments: review inbox does not exist")

    def test_text_content_serializes_validated_structured_content(self):
        import json
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "memory.md").write_text(
            "# Memory\nDurable agent memory.\n",
            encoding="utf-8",
        )
        executor = ToolExecutor(Vault(root))

        for name, arguments in [
                ("search_wiki", {"query": "durable"}),
                ("read_page", {"path": "wiki/concepts/memory.md"}),
                ("health_status", {}),
            ]:
            with self.subTest(tool=name):
                result = executor.execute(name, arguments)
                self.assertFalse(result.is_error, result)
                self.assertEqual(
                    json.loads(result.content[0]["text"]),
                    result.structured_content,
                )

    def test_review_routed_capture_is_valid_structured_output(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        class ReviewVault(Vault):
            def capture_memory(self, **_arguments):
                return {
                    "action": "review",
                    "path": "reviews/inbox.md",
                    "review_title": "Needs Review",
                    "page_type": "decision",
                    "status": "active",
                    "privacy": "personal",
                    "confidence": "low",
                    "review_required": True,
                    "decision_reason": "Human judgment required.",
                    "warnings": [],
                    "routing_reasons": ["low_confidence"],
                    "duplicate_candidates": [],
                    "contradiction_candidates": [],
                    "commit": {"committed": True},
                    "outcome": "routed_review",
                    "degraded": False,
                    "degraded_reasons": [],
                }

        _temp_dir, root = self.make_root()
        executor = ToolExecutor(
            ReviewVault(
                root,
                write_enabled=True,
                openai_enabled=True,
                openai_client=FakeOpenAIClient(),
            )
        )
        result = executor.execute(
            "capture_memory", {"content": "Durable context.", "purpose": "request_review"}
        )

        self.assertFalse(result.is_error, result)
        self.assertEqual(
            result.structured_content["review_title"],
            "Needs Review",
        )

    def test_connector_tool_results_validate_at_runtime(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        class ConnectorVault(Vault):
            def ingest_connector_event(self, **arguments):
                return {
                    "event_key": "0" * 64,
                    "connector": arguments["connector"],
                    "event_id": arguments["event_id"],
                    "payload_hash": "sha256:" + "0" * 64,
                    "outcome": "accepted",
                    "quarantine_reason": "",
                    "event_path": "raw/events/gmail/event-key.json",
                    "raw_path": "raw/sources/source.md",
                    "summary_path": "wiki/sources/source.md",
                    "commit": {"committed": True},
                    "embedding_refresh": {},
                }

            def connector_event_status(self, connector, event_id):
                return {
                    "found": True,
                    "schema_version": "1",
                    "projection_version": "1",
                    "status": "accepted",
                    "connector": connector,
                    "event_id": event_id,
                    "event_key": "0" * 64,
                    "payload_hash": "sha256:" + "0" * 64,
                    "received_at": "2026-07-20T19:00:00Z",
                    "observed_at": "2026-07-20T18:00:00Z",
                    "event_path": "raw/events/gmail/event-key.json",
                    "raw_path": "raw/sources/source.md",
                    "summary_path": "wiki/sources/source.md",
                    "quarantine_reason": "",
                }

            def replay_connector_event(self, connector, event_id):
                return {
                    "event_key": "0" * 64,
                    "connector": connector,
                    "event_id": event_id,
                    "outcome": "already_applied",
                    "reason": "",
                    "event_path": "raw/events/gmail/event-key.json",
                    "raw_path": "raw/sources/source.md",
                    "summary_path": "wiki/sources/source.md",
                    "commit": {},
                    "embedding_refresh": {},
                }

        _temp_dir, root = self.make_root()
        executor = ToolExecutor(
            ConnectorVault(root, write_enabled=True)
        )
        calls = [
            (
                "ingest_connector_event",
                {
                    "connector": "gmail",
                    "event_id": "message-1",
                    "event_type": "message.received",
                    "observed_at": "2026-07-20T18:00:00Z",
                    "title": "Message",
                    "content": "Body",
                },
            ),
            (
                "connector_event_status",
                {"connector": "gmail", "event_id": "message-1"},
            ),
            (
                "replay_connector_event",
                {"connector": "gmail", "event_id": "message-1"},
            ),
        ]
        for name, arguments in calls:
            with self.subTest(name=name):
                result = executor.execute(name, arguments)
                self.assertFalse(result.is_error, result)

    def test_connector_inputs_are_rejected_before_handler(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        class CountingVault(Vault):
            connector_calls = 0

            def ingest_connector_event(self, **arguments):
                self.connector_calls += 1
                return {}

        _temp_dir, root = self.make_root()
        vault = CountingVault(root, write_enabled=True)
        executor = ToolExecutor(vault)
        base = {
            "connector": "gmail",
            "event_id": "message-1",
            "event_type": "message.received",
            "observed_at": "2026-07-20T18:00:00Z",
            "title": "Message",
            "content": "Body",
        }
        invalid = (
            {**base, "connector": "Gmail"},
            {**base, "observed_at": "yesterday"},
            {
                **base,
                "metadata": {
                    f"key-{index}": index
                    for index in range(33)
                },
            },
            {**base, "metadata": {"Bad Key": "value"}},
            {**base, "metadata": {"score": float("inf")}},
        )
        for arguments in invalid:
            result = executor.execute("ingest_connector_event", arguments)
            self.assertTrue(result.is_error, result)
        self.assertEqual(vault.connector_calls, 0)

    def test_connector_output_enum_is_enforced(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        class InvalidConnectorVault(Vault):
            def ingest_connector_event(self, **arguments):
                return {
                    "event_key": "0" * 64,
                    "connector": arguments["connector"],
                    "event_id": arguments["event_id"],
                    "payload_hash": "sha256:" + "0" * 64,
                    "outcome": "unexpected",
                    "quarantine_reason": "",
                    "event_path": "",
                    "raw_path": "",
                    "summary_path": "",
                    "commit": {},
                    "embedding_refresh": {},
                }

        _temp_dir, root = self.make_root()
        result = ToolExecutor(
            InvalidConnectorVault(root, write_enabled=True)
        ).execute(
            "ingest_connector_event",
            {
                "connector": "gmail",
                "event_id": "message-1",
                "event_type": "message.received",
                "observed_at": "2026-07-20T18:00:00Z",
                "title": "Message",
                "content": "Body",
            },
        )

        self.assertTrue(result.is_error)
        self.assertIn(
            "invalid structured output",
            result.content[0]["text"],
        )


if __name__ == "__main__":
    unittest.main()
