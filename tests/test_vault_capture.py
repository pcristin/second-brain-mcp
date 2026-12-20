"""Focused regression tests: capture."""

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class VaultCaptureTests(VaultTestCase):
    def test_capture_contradictions_use_intraday_utc_instant(self):
        from datetime import datetime, timezone
        from unittest.mock import patch

        from second_brain_mcp.claim_extraction import extract_page_intelligence
        from second_brain_mcp.server import Vault

        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 9, 24, 15, 0, tzinfo=timezone.utc)

        _temp_dir, root = self.make_root()
        vault = Vault(root)
        intelligence = extract_page_intelligence(
            "wiki/decisions/current-target.md",
            "---\n"
            "title: Alpha Deployment\n"
            "type: decision\n"
            "status: active\n"
            "privacy: personal\n"
            "valid_from: 2026-09-24T14:00:00Z\n"
            "---\n\n"
            "# Alpha Deployment\n\n"
            "Alpha deployment uses production.\n",
        )
        vault._memory_graph().store.replace_page(intelligence)

        with patch("second_brain_mcp.capture_candidates.datetime", FrozenDateTime):
            candidates = vault._contradiction_candidates(
                {
                    "title": "Alpha deployment",
                    "summary": "",
                    "body": "Alpha deployment uses staging.",
                }
            )

        self.assertEqual(
            [item["path"] for item in candidates],
            ["wiki/decisions/current-target.md"],
        )

    def test_draft_concepts_from_source_uses_openai_client_and_local_fallback(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        fake = FakeOpenAIClient()
        drafted = Vault(root, openai_enabled=True, openai_client=fake).draft_concepts_from_source(
            content="Alpha concept. Beta fact."
        )
        fallback = Vault(root, openai_enabled=True, openai_client=object()).draft_concepts_from_source(
            content="Alpha concept.\nBeta fact."
        )

        self.assertEqual(drafted["concepts"][0]["title"], "Drafted Concept")
        self.assertEqual(fallback["mode"], "local_fallback")
        self.assertIn("Alpha concept.", fallback["facts"])



    def test_capture_memory_sensitive_content_routes_to_review_without_openai_or_canonical_write(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=SensitiveShouldNotDraftOpenAIClient())

        result = vault.capture_memory(content="Service credential api_key=abc123 should be rotated.", purpose='record')

        self.assertEqual(result["action"], "review")
        self.assertEqual(result["path"], "reviews/inbox.md")
        self.assertTrue(result["review_required"])
        self.assertEqual(result["routing_reasons"], ["sensitive_content"])
        self.assertEqual(result["privacy"], "sensitive")
        self.assertFalse((root / "wiki" / "queries").exists())
        inbox = (root / "reviews" / "inbox.md").read_text(encoding="utf-8")
        self.assertIn("- Routing reasons: sensitive_content", inbox)
        self.assertIn("[redacted sensitive material]", inbox)
        self.assertNotIn("abc123", inbox)

    def test_capture_memory_sensitive_content_routes_to_review_before_openai_gate(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True, openai_enabled=False)

        result = vault.capture_memory(content="Service credential api_key=abc123 should be rotated.", purpose='record')

        self.assertEqual(result["action"], "review")
        self.assertEqual(result["routing_reasons"], ["sensitive_content"])
        inbox = (root / "reviews" / "inbox.md").read_text(encoding="utf-8")
        self.assertIn("[redacted sensitive material]", inbox)
        self.assertNotIn("abc123", inbox)

    def test_capture_memory_sensitive_intent_routes_to_review_before_openai(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=SensitiveShouldNotDraftOpenAIClient())

        result = vault.capture_memory(
            content="Service credential handling should be reviewed.",
            intent="api_key=abc123",
         purpose='record')

        self.assertEqual(result["action"], "review")
        self.assertEqual(result["routing_reasons"], ["sensitive_content"])
        inbox = (root / "reviews" / "inbox.md").read_text(encoding="utf-8")
        self.assertIn("[redacted sensitive material]", inbox)
        self.assertNotIn("abc123", inbox)

    def test_capture_memory_truncated_private_key_body_is_redacted_from_review(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=SensitiveShouldNotDraftOpenAIClient())

        result = vault.capture_memory(
            content="-----BEGIN OPENSSH PRIVATE KEY-----\nleaked-key-body-without-footer",
         purpose='record')

        self.assertEqual(result["action"], "review")
        inbox = (root / "reviews" / "inbox.md").read_text(encoding="utf-8")
        self.assertIn("[redacted sensitive material]", inbox)
        self.assertNotIn("leaked-key-body-without-footer", inbox)




    def test_contradiction_candidates_skip_page_scan_without_claims(self):
        from second_brain_mcp.server import Vault

        class NoScanVault(Vault):
            def _wiki_embedding_pages(self):
                raise AssertionError("wiki pages should not be scanned when draft has no simple claims")

        vault = NoScanVault(root=Path("/tmp"))

        self.assertEqual(
            vault._contradiction_candidates(
                {
                    "title": "Tiny note",
                    "summary": "Remember this later.",
                    "body": "No structured subject relation value claim here.",
                }
            ),
            [],
        )

    def test_save_memory_direct_trusted_write_remains_canonical_without_review(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)

        result = vault.save_memory(
            title="Trusted Direct Save",
            content="Trusted direct saves are canonical when the caller uses the explicit write API.",
            page_type="decision",
            confidence="high",
        )

        self.assertTrue(result["path"].startswith("wiki/decisions/"))
        self.assertFalse((root / "reviews" / "inbox.md").exists())
        page = (root / result["path"]).read_text(encoding="utf-8")
        self.assertIn("review_required: false", page)







    def test_record_retains_original_without_openai_or_canonical_write(self):
        from second_brain_mcp.vault import Vault
        _,root=self.make_root();vault=Vault(root,write_enabled=True)
        result=vault.capture_memory(content='Only staging is approved.',purpose='record')
        self.assertEqual(result['action'],'recorded')
        self.assertEqual(result['outcome'],'recorded_unverified')
        self.assertFalse(result['verification']['facts_externally_verified'])
        self.assertTrue(result['path'].startswith('raw/sources/capture-'))
        self.assertFalse((root/'wiki/projects').exists())
        self.assertFalse((root/'reviews/inbox.md').exists())

    def test_provider_draft_variants_cannot_change_recorded_original(self):
        from second_brain_mcp.vault import Vault
        from unittest.mock import patch
        for client in (LowConfidenceOpenAIClient(),FlakyOpenAIClient(),EmptyDraftOpenAIClient(),MissingListFieldsOpenAIClient()):
            _,root=self.make_root();vault=Vault(root,write_enabled=True,openai_enabled=True,openai_client=client)
            with patch.object(client,'draft_memory',side_effect=AssertionError('draft forbidden')) as drafting:
                result=vault.capture_memory(content='Keep the exact unresolved condition.',purpose='record')
            drafting.assert_not_called()
            self.assertEqual(result['action'],'recorded')
            self.assertIn('Keep the exact unresolved condition.',(root/result['path']).read_text())

    def test_conflicting_capture_does_not_rewrite_canonical_policy(self):
        from second_brain_mcp.vault import Vault
        _,root=self.make_root();vault=Vault(root,write_enabled=True)
        existing=vault.save_memory(title='Deployment target',content='Alpha uses production.',page_type='decision')
        before=(root/existing['path']).read_bytes()
        result=vault.capture_memory(content='Alpha uses staging.',purpose='record')
        self.assertEqual(result['action'],'recorded')
        self.assertEqual((root/existing['path']).read_bytes(),before)
        self.assertFalse((root/'reviews/inbox.md').exists())

    def test_identical_original_is_idempotent_but_changed_original_distinct(self):
        from second_brain_mcp.vault import Vault
        _,root=self.make_root();vault=Vault(root,write_enabled=True)
        first=vault.capture_memory(content='Original scope.',purpose='record')
        again=vault.capture_memory(content='Original scope.',purpose='record')
        changed=vault.capture_memory(content='Changed scope.',purpose='record')
        self.assertEqual(first['path'],again['path'])
        self.assertNotEqual(first['path'],changed['path'])
        self.assertTrue(again['recording']['durable_receipt']['replayed'])
