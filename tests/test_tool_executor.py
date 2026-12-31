"""Behavioral parity tests for transport-neutral MCP tool execution."""

import hashlib
import json
from unittest.mock import patch

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class ToolExecutorTests(VaultTestCase):
    def test_stale_page_error_does_not_expose_arbitrary_handler_details(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        _temp_dir, root = self.make_root()
        vault = Vault(root)
        executor = ToolExecutor(vault)
        for error in (ValueError("source_changed PRIVATE-DETAIL"), RuntimeError("source_changed")):
            with self.subTest(error=error), patch.object(Vault, "read_page_snapshot", side_effect=error):
                result = executor.execute("read_page", {"path": "wiki/index.md"})
                self.assertTrue(result.is_error)
                self.assertIsNone(result.structured_content)
                self.assertEqual(result.content, [{"type": "text", "text": "internal tool error"}])

    def test_search_wiki_serializes_structured_content(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "memory.md").write_text(
            "# Memory\nDurable agent memory.\n", encoding="utf-8"
        )

        result = ToolExecutor(Vault(root)).execute(
            "search_wiki", {"query": "durable"}
        )

        self.assertFalse(result.is_error)
        self.assertEqual(
            result.structured_content["items"][0]["path"],
            "wiki/concepts/memory.md",
        )
        self.assertEqual(
            result.content,
            [
                {
                    "type": "text",
                    "text": json.dumps(
                        result.structured_content, ensure_ascii=False
                    ),
                }
            ],
        )
        self.assertEqual(
            result.to_wire(),
            {
                "content": result.content,
                "structuredContent": result.structured_content,
                "isError": False,
            },
        )

    def test_invalid_arguments_do_not_invoke_handler(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        class CountingVault(Vault):
            search_calls = 0

            def search_wiki(self, query):
                self.search_calls += 1
                return super().search_wiki(query)

        _temp_dir, root = self.make_root()
        vault = CountingVault(root)

        result = ToolExecutor(vault).execute(
            "search_wiki", {"query": 7}
        )

        self.assertTrue(result.is_error)
        self.assertIn("invalid tool arguments", result.content[0]["text"])
        self.assertEqual(vault.search_calls, 0)

    def test_invalid_argument_error_does_not_persist_caller_property_name(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        _temp_dir, root = self.make_root()
        sentinel = "PRIVATE-ARGUMENT-PROPERTY-SENTINEL"

        result = ToolExecutor(Vault(root)).execute(
            "search_wiki",
            {"query": "memory", sentinel: True},
        )

        self.assertTrue(result.is_error)
        self.assertIn("additional property", result.content[0]["text"])
        self.assertNotIn(sentinel, str(result.to_wire()))
        audit_text = (root / ".second-brain-cache" / "audit.jsonl").read_text(
            encoding="utf-8"
        )
        self.assertNotIn(sentinel, audit_text)

    def test_invalid_output_returns_sanitized_error(self):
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
        self.assertIn("invalid structured output", result.content[0]["text"])
        self.assertNotIn("private_result", str(result.to_wire()))
        self.assertNotIn("must not cross", str(result.to_wire()))

    def test_gated_save_memory_returns_audited_error(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        _temp_dir, root = self.make_root()
        result = ToolExecutor(Vault(root)).execute(
            "save_memory", {"title": "Denied", "content": "No write gate."}
        )

        self.assertTrue(result.is_error)
        self.assertIn("--enable-write", result.content[0]["text"])
        audit_text = (root / ".second-brain-cache" / "audit.jsonl").read_text(
            encoding="utf-8"
        )
        self.assertIn('"tool": "save_memory"', audit_text)
        self.assertIn('"ok": false', audit_text)

    def test_capture_memory_failure_has_system_failure_shape(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        class FailingCaptureVault(Vault):
            def capture_memory(self, **_arguments):
                raise OSError("disk full")

        _temp_dir, root = self.make_root()
        result = ToolExecutor(
            FailingCaptureVault(
                root,
                write_enabled=True,
                openai_enabled=True,
                openai_client=FakeOpenAIClient(),
            )
        ).execute("capture_memory", {"content": "Alpha context.", "purpose": "record"})

        self.assertTrue(result.is_error)
        self.assertEqual(result.structured_content["outcome"], "system_failure")
        self.assertFalse(result.structured_content["degraded"])
        self.assertEqual(result.structured_content["degraded_reasons"], [])

    def test_successful_write_survives_observability_failures(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        class FailingObservabilityVault(Vault):
            save_calls = 0

            def save_memory(self, **arguments):
                self.save_calls += 1
                return super().save_memory(**arguments)

            def audit_tool_call(self, *_args, **_kwargs):
                raise RuntimeError("PRIVATE-AUDIT-SENTINEL")

        _temp_dir, root = self.make_root()
        vault = FailingObservabilityVault(root, write_enabled=True)

        with patch(
            "second_brain_mcp.tool_executor.record_metric",
            side_effect=RuntimeError("PRIVATE-METRIC-SENTINEL"),
        ):
            try:
                result = ToolExecutor(vault).execute(
                    "save_memory",
                    {"title": "Written once", "content": "Durable body."},
                )
            except Exception as exc:
                self.fail(f"observability failure escaped: {type(exc).__name__}")

        self.assertFalse(result.is_error, result.content)
        self.assertEqual(vault.save_calls, 1)
        self.assertTrue((root / result.structured_content["path"]).is_file())
        self.assertNotIn("PRIVATE-", json.dumps(result.to_wire()))

    def test_failed_handler_survives_observability_failures(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        class FailingVault(Vault):
            def capture_memory(self, **_arguments):
                raise OSError("PRIVATE-HANDLER-SENTINEL")

            def audit_tool_call(self, *_args, **_kwargs):
                raise RuntimeError("PRIVATE-AUDIT-SENTINEL")

        _temp_dir, root = self.make_root()
        vault = FailingVault(
            root,
            write_enabled=True,
            openai_enabled=True,
            openai_client=FakeOpenAIClient(),
        )

        with patch(
            "second_brain_mcp.tool_executor.record_metric",
            side_effect=RuntimeError("PRIVATE-METRIC-SENTINEL"),
        ):
            try:
                result = ToolExecutor(vault).execute(
                    "capture_memory", {"content": "Alpha context.", "purpose": "record"}
                )
            except Exception as exc:
                self.fail(f"observability failure escaped: {type(exc).__name__}")

        self.assertTrue(result.is_error)
        self.assertEqual(result.content[0]["text"], "internal tool error")
        self.assertEqual(result.structured_content["outcome"], "system_failure")
        self.assertNotIn("PRIVATE-", json.dumps(result.to_wire()))

    def test_unknown_tool_error_survives_observability_failures(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor, UnknownToolError

        class FailingAuditVault(Vault):
            def audit_tool_call(self, *_args, **_kwargs):
                raise RuntimeError("PRIVATE-AUDIT-SENTINEL")

        _temp_dir, root = self.make_root()
        with patch(
            "second_brain_mcp.tool_executor.record_metric",
            side_effect=RuntimeError("PRIVATE-METRIC-SENTINEL"),
        ):
            try:
                with self.assertRaisesRegex(
                    UnknownToolError, "^invalid params$"
                ):
                    ToolExecutor(FailingAuditVault(root)).execute("missing", {})
            except Exception as exc:
                self.fail(f"observability failure escaped: {type(exc).__name__}")

    def test_unavailable_tool_result_survives_observability_failures(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        class FailingAuditVault(Vault):
            def audit_tool_call(self, *_args, **_kwargs):
                raise RuntimeError("PRIVATE-AUDIT-SENTINEL")

        _temp_dir, root = self.make_root()
        with patch(
            "second_brain_mcp.tool_executor.record_metric",
            side_effect=RuntimeError("PRIVATE-METRIC-SENTINEL"),
        ):
            try:
                result = ToolExecutor(FailingAuditVault(root)).execute(
                    "save_memory", {"title": "Denied", "content": "Body"}
                )
            except Exception as exc:
                self.fail(f"observability failure escaped: {type(exc).__name__}")

        self.assertTrue(result.is_error)
        self.assertIn("--enable-write", result.content[0]["text"])
        self.assertNotIn("PRIVATE-", json.dumps(result.to_wire()))

    def test_unknown_tool_audits_hash_and_raises_sanitized_error(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor, UnknownToolError

        class RecordingVault(Vault):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.audit_events = []

            def audit_tool_call(self, name, arguments, **kwargs):
                self.audit_events.append((name, arguments, kwargs))
                return super().audit_tool_call(name, arguments, **kwargs)

        _temp_dir, root = self.make_root()
        unknown_name = "not_a_real_tool"
        vault = RecordingVault(root)

        with self.assertRaisesRegex(UnknownToolError, "^invalid params$"):
            ToolExecutor(vault).execute(unknown_name, {})

        audit_name, audit_arguments, _audit_fields = vault.audit_events[0]
        self.assertEqual(audit_name, "unknown_tool")
        self.assertEqual(
            audit_arguments["unknown_tool"]["tool_name_sha256"],
            hashlib.sha256(unknown_name.encode("utf-8")).hexdigest(),
        )
        self.assertEqual(audit_arguments["arguments"], {})
        audit_text = (root / ".second-brain-cache" / "audit.jsonl").read_text(
            encoding="utf-8"
        )
        self.assertNotIn(unknown_name, audit_text)

    def test_unknown_tool_caller_cannot_replace_audited_name_digest(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor, UnknownToolError

        class RecordingVault(Vault):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.audit_arguments = None

            def audit_tool_call(self, name, arguments, **kwargs):
                self.audit_arguments = arguments
                return super().audit_tool_call(name, arguments, **kwargs)

        _temp_dir, root = self.make_root()
        unknown_name = "private_unknown_tool"
        supplied = {
            "tool_name_sha256": "0" * 64,
            "unknown_tool": {"tool_name_sha256": "1" * 64},
        }
        vault = RecordingVault(root)

        with self.assertRaisesRegex(UnknownToolError, "^invalid params$"):
            ToolExecutor(vault).execute(unknown_name, supplied)

        self.assertEqual(
            vault.audit_arguments["unknown_tool"],
            {
                "tool_name_sha256": hashlib.sha256(
                    unknown_name.encode("utf-8")
                ).hexdigest()
            },
        )
        self.assertEqual(vault.audit_arguments["arguments"], supplied)

    def test_metrics_status_does_not_record_its_own_call(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        _temp_dir, root = self.make_root()
        result = ToolExecutor(Vault(root)).execute("metrics_status", {})

        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content["tool_calls"]["total"], 0)
