from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from second_brain_mcp.tool_catalog import tool_definitions
from second_brain_mcp.tool_contracts import normalize_tool_result
from second_brain_mcp.tool_registry import build_tool_registry


class ToolRegistryTests(unittest.TestCase):
    def _vault(
        self,
        *,
        write_enabled: bool = False,
        openai_enabled: bool = False,
    ) -> MagicMock:
        vault = MagicMock()
        vault.write_enabled = write_enabled
        vault.openai_enabled = openai_enabled
        return vault

    def test_fully_enabled_registry_matches_catalog(self) -> None:
        vault = self._vault(
            write_enabled=True,
            openai_enabled=True,
        )

        registry = build_tool_registry(vault)
        catalog_names = {
            tool["name"]
            for tool in tool_definitions(
                write_enabled=True,
                openai_enabled=True,
            )
        }

        self.assertEqual(set(registry), catalog_names)
        self.assertEqual(len(registry), 61)

    def test_registry_respects_write_and_openai_gates(self) -> None:
        for write_enabled, openai_enabled in (
            (False, False),
            (True, False),
            (False, True),
            (True, True),
        ):
            with self.subTest(
                write_enabled=write_enabled,
                openai_enabled=openai_enabled,
            ):
                vault = self._vault(
                    write_enabled=write_enabled,
                    openai_enabled=openai_enabled,
                )
                registry = build_tool_registry(vault)
                catalog_names = {
                    tool["name"]
                    for tool in tool_definitions(
                        write_enabled=write_enabled,
                        openai_enabled=openai_enabled,
                    )
                }
                self.assertEqual(set(registry), catalog_names)

    def test_registry_preserves_handler_defaults_and_keywords(self) -> None:
        vault = self._vault()
        vault.list_recent.return_value = []
        vault.recall_context.return_value = {"mode": "lexical_only"}
        registry = build_tool_registry(vault)

        registry["list_recent"].invoke({})
        registry["recall_context"].invoke({"query": "memory"})

        vault.list_recent.assert_called_once_with(10)
        vault.recall_context.assert_called_once_with(
            query="memory",
            page_types=None,
            limit=10,
            include_recent=True,
            mode="fast",
            scope=None,
            as_of=None,
        )

    def test_recall_registry_forwards_temporal_inputs(self) -> None:
        vault = self._vault()
        registry = build_tool_registry(vault)

        registry["recall_context"].invoke(
            {"query": "gateway", "scope": "atlas", "as_of": "2026-10-01"}
        )

        vault.recall_context.assert_called_once_with(
            query="gateway",
            page_types=None,
            limit=10,
            include_recent=True,
            mode="fast",
            scope="atlas",
            as_of="2026-10-01",
        )

    def test_list_reviews_handler_forwards_cursor_and_preserves_defaults(self) -> None:
        vault = self._vault()
        registry = build_tool_registry(vault)

        registry["list_reviews"].invoke({"cursor": "page-token"})

        vault.list_reviews.assert_called_once_with(
            review_id="",
            status="unresolved",
            limit=20,
            include_raw=False,
            cursor="page-token",
        )

    def test_connector_handlers_preserve_gates_and_keywords(self) -> None:
        vault = self._vault(write_enabled=True)
        registry = build_tool_registry(vault)
        event = {
            "connector": "gmail",
            "event_id": "message-1",
            "event_type": "message.received",
            "observed_at": "2026-07-20T18:00:00Z",
            "title": "Message",
            "content": "Body",
        }

        registry["ingest_connector_event"].invoke(event)
        registry["connector_event_status"].invoke(
            {"connector": "gmail", "event_id": "message-1"}
        )
        registry["replay_connector_event"].invoke(
            {"connector": "gmail", "event_id": "message-1"}
        )

        vault.ingest_connector_event.assert_called_once_with(**event)
        vault.connector_event_status.assert_called_once_with(
            "gmail",
            "message-1",
        )
        vault.replay_connector_event.assert_called_once_with(
            "gmail",
            "message-1",
        )
        read_only = build_tool_registry(self._vault())
        self.assertIn("connector_event_status", read_only)
        self.assertNotIn("ingest_connector_event", read_only)
        self.assertNotIn("replay_connector_event", read_only)

    def test_normalizer_wraps_lists_and_scalar_page_content(self) -> None:
        self.assertEqual(
            normalize_tool_result("search_wiki", [{"path": "wiki/a.md"}]),
            {"items": [{"path": "wiki/a.md"}]},
        )
        snapshot = {"content": "# Memory", "content_sha256": "0" * 64}
        self.assertIs(normalize_tool_result("read_page", snapshot), snapshot)
        with self.assertRaises(TypeError):
            normalize_tool_result("read_page", "# Memory")
        payload = {"ok": True}
        self.assertIs(
            normalize_tool_result("health_status", payload),
            payload,
        )


if __name__ == "__main__":
    unittest.main()
