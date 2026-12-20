"""Migration callers need actionable errors without source text disclosure."""

import json

try:
    from .second_brain_test_support import VaultTestCase
except ImportError:
    from second_brain_test_support import VaultTestCase
from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault


class MigrationValidationErrorTests(VaultTestCase):
    def test_oversized_memory_reports_limit_without_writing(self):
        _, root = self.make_root()

        def wiki_snapshot():
            return {path: path.read_bytes() for path in (root / "wiki").rglob("*.md")}

        before = wiki_snapshot()
        result = ToolExecutor(Vault(root, write_enabled=True)).execute(
            "save_memory", {"title": "Archive", "content": "x" * 20001}
        )
        self.assertTrue(result.is_error)
        self.assertIn("content is too long", result.content[0]["text"])
        self.assertIn("20000", result.content[0]["text"])
        self.assertEqual(wiki_snapshot(), before)

    def test_source_validation_reports_reason_without_echoing_source(self):
        cases = [
            ({"content": "x" * 1000001}, "1000000"),
            ({"content": "token: REDACTED-PRIVATE-SENTINEL"}, "sensitive material"),
            ({"content": "Ordinary source.", "notes": "token: REDACTED-PRIVATE-SENTINEL"}, "notes"),
            ({"content": "Ordinary source.", "title": "x" * 121}, "title is too long"),
        ]
        for arguments, expected in cases:
            with self.subTest(expected=expected):
                _, root = self.make_root()
                supplied = {"title": "Archive", **arguments}
                result = ToolExecutor(Vault(root, write_enabled=True)).execute(
                    "ingest_source", supplied
                )
                self.assertTrue(result.is_error)
                self.assertIn(expected, result.content[0]["text"])
                audit = (root / ".second-brain-cache" / "audit.jsonl").read_text()
                self.assertNotIn("REDACTED-PRIVATE-SENTINEL", json.dumps(result.to_wire()) + audit)
                self.assertFalse((root / "raw").exists())
                self.assertFalse((root / "wiki" / "sources").exists())

    def test_unexpected_value_error_remains_private(self):
        class BrokenVault(Vault):
            def ingest_source(self, **arguments):
                raise ValueError("content is too long PRIVATE-EXCEPTION-SENTINEL")

        _, root = self.make_root()
        result = ToolExecutor(BrokenVault(root, write_enabled=True)).execute(
            "ingest_source", {"title": "Archive", "content": "Ordinary source."}
        )
        self.assertTrue(result.is_error)
        self.assertEqual(result.content[0]["text"], "internal tool error")
        self.assertNotIn("PRIVATE-EXCEPTION-SENTINEL", json.dumps(result.to_wire()))
