"""Full extracted sources retain their text without expanding curated memory."""

import hashlib

from tests.second_brain_test_support import VaultTestCase
from second_brain_mcp.vault import Vault


class FullSourceIngestionTests(VaultTestCase):
    def test_full_source_boundary_preserves_raw_hash_and_review_separation(self):
        _, root = self.make_root()
        vault = Vault(root, write_enabled=True, openai_enabled=False)
        ending = "Final page contains the retained tail."
        content = ("A source paragraph.\n" * 50000)[:1000000 - len(ending)] + ending
        self.assertEqual(len(content), 1000000)

        result = vault.ingest_source(
            title="Complete Paper", content=content,
            source_uri="https://example.invalid/paper.pdf", source_type="pdf",
        )

        raw = (root / result["raw_path"]).read_text(encoding="utf-8")
        summary = (root / result["summary_path"]).read_text(encoding="utf-8")
        review = (root / "reviews/inbox.md").read_text(encoding="utf-8")
        self.assertTrue(raw.endswith(content + "\n"))
        self.assertEqual(result["content_hash"], "sha256:" + hashlib.sha256(content.encode()).hexdigest())
        self.assertTrue(result["review_required"])
        self.assertEqual(result["review"]["status"], "unresolved")
        self.assertIn("trust_zone: external", summary)
        self.assertIn("source_ingest_requires_review", review)
        self.assertIn(result["raw_path"], review)
        self.assertIn('source_uri: "https://example.invalid/paper.pdf"', raw)
        self.assertLess(len(summary), 20000)
        self.assertNotIn(ending, summary)
        self.assertNotIn(ending, review)
        self.assertEqual(len(list((root / "raw/sources").glob("*.md"))), 1)
        self.assertFalse((root / "wiki/decisions").exists())

    def test_oversized_source_is_rejected_before_any_write(self):
        _, root = self.make_root()
        vault = Vault(root, write_enabled=True, openai_enabled=False)
        with self.assertRaisesRegex(ValueError, "1000000"):
            vault.ingest_source(title="Too Large", content="x" * 1000001)
        self.assertFalse((root / "raw").exists())
        self.assertFalse((root / "wiki/sources").exists())
        self.assertFalse((root / "reviews").exists())

    def test_sensitive_content_beyond_old_limit_is_rejected(self):
        _, root = self.make_root()
        vault = Vault(root, write_enabled=True, openai_enabled=False)
        with self.assertRaisesRegex(ValueError, "sensitive"):
            vault.ingest_source(title="Sensitive Tail", content="Ordinary text.\n" * 2000 + "api_key=fixture")
        self.assertFalse((root / "raw").exists())

    def test_curated_save_and_capture_still_reject_more_than_20000(self):
        _, root = self.make_root()
        vault = Vault(root, write_enabled=True, openai_enabled=False)
        with self.assertRaisesRegex(ValueError, "too long"):
            vault.save_memory(title="Too Large", content="x" * 20001, page_type="idea")
        capture = vault.capture_memory(content="x" * 20001, purpose='record')
        self.assertEqual(capture["outcome"], "rejected_validation")
        self.assertEqual(capture["field"], "content")
        self.assertIn("too long", capture["error"])
        self.assertFalse((root / "wiki/ideas").exists())
