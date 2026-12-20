"""Untrusted source projection boundary tests."""

from __future__ import annotations

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class SourceProjectionTests(VaultTestCase):
    def test_source_projection_preserves_review_required_shape(self):
        from second_brain_mcp.source_projection import (
            write_source_projection,
        )
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)

        result = write_source_projection(
            vault,
            title="Imported",
            content="Durable external fact.",
            source_path="",
            source_uri="https://example.invalid/source",
            privacy="personal",
            source_type="web",
            notes="",
        )

        raw = (root / result["raw_path"]).read_text(encoding="utf-8")
        summary = (root / result["summary_path"]).read_text(
            encoding="utf-8"
        )
        self.assertTrue(result["raw_path"].startswith("raw/sources/"))
        self.assertTrue(result["summary_path"].startswith("wiki/sources/"))
        self.assertIn("type: raw-source", raw)
        self.assertIn("trust_zone: external", summary)
        self.assertIn("review_required: true", summary)
        self.assertNotIn(
            "wiki/decisions/",
            " ".join(result["changed_paths"]),
        )
        self.assertEqual(
            (root / "wiki" / "log.md").read_text().strip(),
            "# Log",
        )
        self.assertNotIn("commit", result)
        self.assertNotIn("embedding_refresh", result)

    def test_source_projection_adds_connector_provenance_when_supplied(self):
        from second_brain_mcp.source_projection import (
            write_source_projection,
        )
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)

        result = write_source_projection(
            vault,
            title="Connector Import",
            content="External connector evidence.",
            source_path="",
            source_uri="https://example.invalid/event",
            privacy="personal",
            source_type="text/plain",
            notes="",
            provenance={
                "connector": "gmail",
                "connector_event_id": "message-1",
                "connector_event_type": "message.received",
                "connector_event_key": "abc123",
                "observed_at": "2026-07-20T18:00:00Z",
                "content_type": "text/plain",
            },
            preferred_slug="connector-abc123",
        )

        summary = (root / result["summary_path"]).read_text(
            encoding="utf-8"
        )
        self.assertIn("connector: gmail", summary)
        self.assertIn("connector_event_id: message-1", summary)
        self.assertIn("connector_event_type: message.received", summary)
        self.assertIn("connector_event_key: abc123", summary)
        self.assertIn('observed_at: "2026-07-20T18:00:00Z"', summary)
        self.assertIn("content_type: text/plain", summary)
        self.assertTrue(result["raw_path"].endswith("connector-abc123.md"))


if __name__ == "__main__":
    unittest.main()
