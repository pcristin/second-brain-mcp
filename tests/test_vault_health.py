"""Focused regression tests: health."""

import os
from datetime import datetime, timedelta, timezone

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class VaultHealthTests(VaultTestCase):
    def test_recall_and_capture_tools_are_exposed_with_gates(self):
        from second_brain_mcp.tool_catalog import tool_definitions

        read_tools = {tool["name"] for tool in tool_definitions()}
        openai_only_tools = {tool["name"] for tool in tool_definitions(openai_enabled=True)}
        smart_write_tools = {tool["name"] for tool in tool_definitions(write_enabled=True, openai_enabled=True)}

        self.assertIn("recall_context", read_tools)
        self.assertNotIn("capture_memory", read_tools)
        self.assertNotIn("capture_memory", openai_only_tools)
        self.assertIn("capture_memory", smart_write_tools)
        search_tool = next(tool for tool in tool_definitions() if tool["name"] == "search_wiki")
        save_tool = next(tool for tool in tool_definitions(write_enabled=True) if tool["name"] == "save_memory")
        self.assertTrue(search_tool["annotations"]["readOnlyHint"])
        self.assertFalse(save_tool["annotations"]["readOnlyHint"])
        self.assertFalse(save_tool["annotations"]["destructiveHint"])
        self.assertIn("outputSchema", search_tool)
        capture_tool = next(
            tool
            for tool in tool_definitions(write_enabled=True, openai_enabled=True)
            if tool["name"] == "capture_memory"
        )
        self.assertIn("source_paths", capture_tool["inputSchema"]["properties"])
        self.assertIn("source_uris", capture_tool["inputSchema"]["properties"])
        self.assertIn("Deprecated", capture_tool["inputSchema"]["properties"]["sources"]["description"])
        recall_tool = next(
            tool
            for tool in tool_definitions()
            if tool["name"] == "recall_context"
        )
        self.assertEqual(
            recall_tool["inputSchema"]["properties"]["mode"]["enum"],
            ["fast", "balanced"],
        )

    def test_rebuild_retrieval_index_tool_is_read_only_admin_tool(self):
        from second_brain_mcp.tool_catalog import tool_definitions

        tools = {tool["name"]: tool for tool in tool_definitions(openai_enabled=True)}

        self.assertIn("health_status", tools)
        self.assertTrue(tools["health_status"]["annotations"]["readOnlyHint"])
        self.assertFalse(tools["health_status"]["annotations"]["destructiveHint"])
        self.assertIn("rebuild_retrieval_index", tools)
        self.assertTrue(tools["rebuild_retrieval_index"]["annotations"]["readOnlyHint"])
        self.assertFalse(tools["rebuild_retrieval_index"]["annotations"]["destructiveHint"])
        self.assertIn("reindex_pending_embeddings", tools)
        self.assertFalse(tools["reindex_pending_embeddings"]["annotations"]["readOnlyHint"])
        self.assertIn("limit", tools["reindex_pending_embeddings"]["inputSchema"]["properties"])
        self.assertIn("drain_embedding_queue", tools)
        self.assertFalse(tools["drain_embedding_queue"]["annotations"]["readOnlyHint"])
        self.assertIn("max_jobs", tools["drain_embedding_queue"]["inputSchema"]["properties"])

    def test_health_status_reports_retrieval_and_vector_state_without_openai_calls(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        page = root / "wiki" / "concepts" / "alpha.md"
        page.write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        fake = FakeOpenAIClient()
        vault = Vault(root, openai_enabled=True, openai_client=fake)
        vault.reindex_embeddings()
        call_count = len(fake.embedding_calls)

        initial = vault.health_status()
        page.write_text("# Alpha\nAlpha note changed after indexing.\n", encoding="utf-8")
        stale = vault.health_status()

        self.assertTrue(initial["ok"])
        self.assertTrue(initial["retrieval"]["fresh"])
        self.assertTrue(initial["retrieval"].get("available", False))
        self.assertEqual(initial["vectors"]["pending_embeddings"], 0)
        self.assertFalse(stale["ok"])
        self.assertFalse(stale["retrieval"]["fresh"])
        self.assertTrue(stale["retrieval"].get("available", False))
        self.assertEqual(stale.get("status"), "degraded")
        self.assertTrue(stale.get("available"))
        self.assertIn("retrieval_stale", stale.get("reasons", []))
        self.assertEqual(stale["vectors"]["matching_embeddings"], 1)
        self.assertEqual(len(fake.embedding_calls), call_count)

    def test_missing_retrieval_core_is_unhealthy_and_unavailable(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        health = Vault(root).health_status()

        self.assertEqual(health.get("status"), "unhealthy")
        self.assertFalse(health.get("available", True))
        self.assertFalse(health["retrieval"].get("available", True))
        self.assertIn("retrieval_unavailable", health.get("reasons", []))
        self.assertFalse(health["ok"])

    def test_health_status_surfaces_private_safe_p0_reliability_summaries(self):
        import json

        from second_brain_mcp.metrics import record_metric
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        record_metric(
            root,
            "tool_call",
            tool="capture_memory",
            ok=True,
            duration_ms=25,
            outcome="created",
            content="private capture payload",
        )
        record_metric(
            root,
            "tool_call",
            tool="recall_context",
            ok=True,
            duration_ms=40,
            mode="fast",
            degraded=False,
            query="private recall query",
        )

        reliability = Vault(root).health_status()["reliability"]
        encoded = json.dumps(reliability)

        self.assertEqual(
            reliability["latency"]["by_tool"]["recall_context"]["p95_ms"],
            40,
        )
        self.assertEqual(
            reliability["capture_outcomes"]["by_outcome"]["created"],
            1,
        )
        self.assertEqual(reliability["metrics_schema_version"], "1")
        self.assertEqual(
            reliability["slo"]["status"],
            "insufficient_data",
        )
        self.assertNotIn("private capture payload", encoded)
        self.assertNotIn("private recall query", encoded)

    def test_health_reports_private_safe_connector_envelope_counts(self):
        import json

        from second_brain_mcp.connector_events import (
            accepted_envelope,
            accepted_event_rel,
            atomic_write_json,
            connector_projection_paths,
            normalize_event,
            quarantine_envelope,
            quarantine_event_rel,
        )
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        event = normalize_event(
            {
                "connector": "gmail",
                "event_id": "private-message-id",
                "event_type": "message.received",
                "observed_at": "2026-07-20T18:00:00Z",
                "title": "private title",
                "content": "private body",
                "metadata": {"note": "private metadata"},
            }
        )
        received_at = "2026-07-20T19:00:00Z"
        raw_path, summary_path = connector_projection_paths(
            event,
            received_at,
        )
        atomic_write_json(
            root / accepted_event_rel(event),
            accepted_envelope(
                event,
                raw_path=raw_path,
                summary_path=summary_path,
                received_at=received_at,
            ),
        )
        atomic_write_json(
            root / quarantine_event_rel(event, "sensitive_content"),
            quarantine_envelope(event, "sensitive_content"),
        )
        invalid = (
            root
            / "raw"
            / "events"
            / "gmail"
            / "invalid.json"
        )
        invalid.write_text("{invalid", encoding="utf-8")

        component = Vault(root).health_status()["connector_events"]
        encoded = json.dumps(component)

        self.assertEqual(component["schema_version"], "1")
        self.assertEqual(component["projection_version"], "1")
        self.assertEqual(component["accepted"], 1)
        self.assertEqual(component["quarantined"], 1)
        self.assertEqual(component["invalid_envelopes"], 1)
        self.assertFalse(component["ok"])
        self.assertNotIn("private-message-id", encoded)
        self.assertNotIn("private title", encoded)
        self.assertNotIn("private body", encoded)
        self.assertNotIn("private metadata", encoded)

    def test_connector_health_scan_is_bounded(self):
        from unittest import mock

        from second_brain_mcp import connector_health

        _temp_dir, root = self.make_root()
        folder = root / "raw" / "events" / "gmail"
        folder.mkdir(parents=True)
        (folder / "one.json").write_text("{}", encoding="utf-8")
        (folder / "two.json").write_text("{}", encoding="utf-8")

        with mock.patch.object(
            connector_health,
            "CONNECTOR_HEALTH_FILE_LIMIT",
            1,
        ):
            status = connector_health.connector_event_health(root)

        self.assertFalse(status["ok"])
        self.assertTrue(status["scan_truncated"])
        self.assertEqual(status["scan_limit"], 1)
        self.assertEqual(status["scanned_envelopes"], 1)

    def test_health_redacts_expiry_paths_and_summarizes_reranker(self):
        import json

        from second_brain_mcp.metrics import record_metric
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        private_path = root / "wiki" / "logs" / "private-expiry-marker.md"
        private_path.parent.mkdir(parents=True)
        private_path.write_text(
            "---\n"
            "title: Private Expiry Marker\n"
            "type: log\n"
            "status: active\n"
            "privacy: personal\n"
            "created: 2025-01-01\n"
            "updated: 2025-01-01\n"
            "retention: 1d\n"
            "---\n\n"
            "# Private Expiry Marker\n",
            encoding="utf-8",
        )
        record_metric(
            root,
            "tool_call",
            tool="recall_context",
            ok=True,
            duration_ms=25,
            mode="balanced",
            rerank_status="succeeded",
        )

        health = Vault(root, openai_enabled=True, openai_client=FakeOpenAIClient()).health_status()
        encoded = json.dumps(health)

        self.assertNotIn("private-expiry-marker", encoded)
        self.assertNotIn("expiry_candidates", health["memory_intelligence"])
        self.assertEqual(
            health["memory_intelligence"]["expiry_candidate_count"],
            1,
        )
        self.assertTrue(health["reranker"]["enabled"])
        self.assertEqual(
            health["reranker"]["recent_outcomes"]["succeeded"],
            1,
        )

    def test_reliability_contracts_are_documented(self):
        repository = Path(__file__).resolve().parents[1]
        documentation = (
            (repository / "README.md").read_text(encoding="utf-8")
            + (repository / "schema.md").read_text(encoding="utf-8")
        )

        for contract_term in (
            "source_paths",
            "source_uris",
            "mode=fast",
            "mode=balanced",
            "8-second",
        ):
            self.assertIn(contract_term, documentation)

    def test_health_status_tool_schema_and_dispatch(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_catalog import tool_definitions
        from second_brain_mcp.tool_executor import ToolExecutor

        _temp_dir, root = self.make_root()
        tools = {tool["name"]: tool for tool in tool_definitions(openai_enabled=True)}
        result = ToolExecutor(
            Vault(
                root,
                openai_enabled=True,
                openai_client=FakeOpenAIClient(),
            )
        ).execute(
            "health_status", {}
        )

        self.assertEqual(tools["health_status"]["inputSchema"]["additionalProperties"], False)
        self.assertFalse(result.is_error)
        self.assertIn("retrieval", result.structured_content)
        self.assertIn("vectors", result.structured_content)

    def test_embedding_lineage_tools_validate_runtime_outputs(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        _temp_dir, root = self.make_root()
        page = root / "wiki" / "concepts" / "alpha.md"
        page.parent.mkdir(parents=True)
        page.write_text("# Alpha\n\nDurable semantic target.\n", encoding="utf-8")
        executor = ToolExecutor(
            Vault(
                root,
                openai_enabled=True,
                openai_client=FakeOpenAIClient(),
            )
        )

        for name, arguments in (
            ("embedding_status", {}),
            ("reindex_pending_embeddings", {"limit": 10}),
            ("reindex_embeddings", {}),
        ):
            with self.subTest(tool=name):
                result = executor.execute(name, arguments)
                self.assertFalse(result.is_error)
                self.assertIn(
                    "lineage",
                    result.structured_content,
                )

    def test_embedding_status_defaults_to_openai_large_and_reports_disabled_gate(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()

        status = Vault(root).embedding_status()

        self.assertFalse(status["openai_enabled"])
        self.assertEqual(status["model"], "text-embedding-3-large")
        self.assertEqual(status["dimensions"], 1536)
        self.assertIn("--enable-openai", status["missing_config"])

    def test_embedding_status_reports_pending_embeddings_and_auto_mode(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        old_mode = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDINGS")
        os.environ["SECOND_BRAIN_AUTO_EMBEDDINGS"] = "openai"
        self.addCleanup(
            lambda: os.environ.__setitem__("SECOND_BRAIN_AUTO_EMBEDDINGS", old_mode)
            if old_mode is not None
            else os.environ.pop("SECOND_BRAIN_AUTO_EMBEDDINGS", None)
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        status = vault.embedding_status()

        self.assertEqual(status["chunk_count"], 1)
        self.assertEqual(status["matching_embeddings"], 0)
        self.assertEqual(status["pending_embeddings"], 1)
        self.assertEqual(status["auto_reindex"]["mode"], "openai")
        self.assertFalse(status["auto_reindex"]["enabled"])

    def test_embedding_status_requires_worker_for_effective_auto_reindex(self):
        from second_brain_mcp.server import Vault

        class WorkerDisabledVault(Vault):
            def _embedding_worker_status(self):
                return {
                    "required": True,
                    "available": True,
                    "active": False,
                    "enabled": False,
                    "unit": "second-brain-embedding-worker.timer",
                    "status": "disabled",
                }

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        old_mode = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDINGS")
        os.environ["SECOND_BRAIN_AUTO_EMBEDDINGS"] = "openai"
        self.addCleanup(
            lambda: os.environ.__setitem__("SECOND_BRAIN_AUTO_EMBEDDINGS", old_mode)
            if old_mode is not None
            else os.environ.pop("SECOND_BRAIN_AUTO_EMBEDDINGS", None)
        )
        vault = WorkerDisabledVault(root, openai_enabled=True, openai_client=FakeOpenAIClient())
        vault.rebuild_retrieval_index()

        status = vault.embedding_status()

        self.assertTrue(status["auto_reindex"]["enqueue_enabled"])
        self.assertFalse(status["auto_reindex"]["enabled"])
        self.assertEqual(status["auto_reindex"]["disabled_reason"], "worker_disabled")
        self.assertEqual(status["auto_reindex"]["worker"]["status"], "disabled")
