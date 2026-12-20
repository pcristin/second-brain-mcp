"""Regressions for project isolation in indexed and fallback conflicts."""
import tempfile
import unittest
from pathlib import Path

from second_brain_mcp.claim_extraction import extract_page_intelligence
from second_brain_mcp.claim_store import ClaimStore
from second_brain_mcp.memory_capture import (
    contradiction_candidates_from_pages, extract_simple_claims,
)
from second_brain_mcp.capture_candidates import is_active_canonical_page
from second_brain_test_support import FakeOpenAIClient, VaultTestCase


def draft(scope="alpha"):
    return {"title": "Deployment", "summary": "", "body": "Service uses staging.", "scope": scope}


def page(scope="alpha", **extra):
    return {"path": "wiki/decisions/deployment.md", "title": "Deployment", "status": "active",
            "embedding_text": "Service uses production.", "scope": scope, **extra}


def markdown(scope="alpha", **metadata):
    fields = {"title": "Deployment", "type": "decision", "status": "active", "scope": scope, **metadata}
    return "---\n" + "\n".join(f"{key}: {value}" for key, value in fields.items()) + "\n---\n\n# Deployment\n\nService uses production.\n"


class ConflictScopingTests(unittest.TestCase):
    def test_unbound_pronouns_do_not_identify_entities(self):
        for text in (
            "This is a regional map handoff stored at notes/maps.md.",
            "This is an irrigation fault and lacks a sensor reading.",
            "That uses production.", "These use production.", "They do not use production.",
        ):
            with self.subTest(text=text):
                self.assertEqual(extract_simple_claims(text), [])
        self.assertEqual(extract_simple_claims("Service uses staging.")[0]["key"], "service|use")

    def test_fallback_requires_matching_scope(self):
        for incoming, existing, expected in (
            ("alpha", "beta", 0), ("alpha", "alpha", 1),
            ("global", "alpha", 0), ("alpha", "global", 0),
            ("unknown", "alpha", 0), ("unknown", "unknown", 0),
            ("", "alpha", 0), ("global", "global", 1),
        ):
            with self.subTest(incoming=incoming, existing=existing):
                result = contradiction_candidates_from_pages(
                    draft(incoming), [page(existing)], is_active_canonical_page)
                self.assertEqual(len(result), expected)

    def test_generic_references_need_an_identifier_but_named_changes_still_conflict(self):
        for subject in ("Which", "The PR", "This pull request", "The issue", "This ticket", "The merge request"):
            with self.subTest(subject=subject):
                self.assertEqual(extract_simple_claims(f"{subject} is blocked."), [])
        for subject in ("The PR 312", "PR-42", "The issue tracker", "The user"):
            with self.subTest(subject=subject):
                incoming = dict(draft(), body=f"{subject} is blocked.")
                stored = page(embedding_text=f"{subject} is ready.")
                self.assertTrue(contradiction_candidates_from_pages(incoming, [stored], is_active_canonical_page))

    def test_index_does_not_compare_legacy_generic_pr_subjects(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ClaimStore(Path(temp) / "claims.sqlite3")
            content = markdown("global").replace("Service uses production", "The PR is approved")
            store.replace_page(extract_page_intelligence("wiki/decisions/review.md", content))
            self.assertFalse(store.contradiction_candidates(
                [{"key": "the pr|be", "value": "blocked", "text": "The PR is blocked."}],
                current_date="2026-10-18"))

    def test_legacy_global_pages_still_detect_real_conflicts(self):
        incoming, existing = draft(), page()
        incoming.pop("scope")
        existing.pop("scope")
        result = contradiction_candidates_from_pages(
            incoming, [existing], is_active_canonical_page)
        self.assertEqual([item["path"] for item in result], ["wiki/decisions/deployment.md"])

    def test_indexed_matching_respects_scope_before_limiting(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ClaimStore(Path(temp) / "claims.sqlite3")
            for scope in ("beta", "global", "alpha"):
                store.replace_page(extract_page_intelligence(f"wiki/decisions/{scope}.md", markdown(scope)))
            claims = [{**claim, "scope": "alpha"} for claim in extract_simple_claims("Service uses staging.")]
            result = store.contradiction_candidates(claims, current_date="2026-10-18", limit=1)
            self.assertEqual([item["path"] for item in result], ["wiki/decisions/alpha.md"])

    def test_stored_unbound_subject_cannot_generate_conflicts(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ClaimStore(Path(temp) / "claims.sqlite3")
            store.replace_page(extract_page_intelligence("wiki/decisions/legacy.md", markdown("global").replace("Service", "This")))
            result = store.contradiction_candidates(
                [{"key": "this|use", "value": "staging", "text": "This uses staging."}], current_date="2026-10-18")
            self.assertEqual(result, [])

    def test_indexed_unknown_and_global_scopes_are_not_wildcards(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ClaimStore(Path(temp) / "claims.sqlite3")
            for scope in ("alpha", "global", "unknown"):
                store.replace_page(extract_page_intelligence(f"wiki/decisions/{scope}.md", markdown(scope)))
            for scope, expected in (("global", ["wiki/decisions/global.md"]), ("unknown", []), ("", [])):
                with self.subTest(scope=scope):
                    claims = [{**claim, "scope": scope} for claim in extract_simple_claims("Service uses staging.")]
                    result = store.contradiction_candidates(claims, current_date="2026-10-18")
                    self.assertEqual([item["path"] for item in result], expected)


class EchoDraftClient(FakeOpenAIClient):
    def draft_memory(self, content, intent=""):
        result = super().draft_memory(content, intent)
        result.update(title="New Deployment", summary="", body=content, scope="beta")
        result["summary"] = "Deployment update."
        return result


class CaptureConflictScopingTests(VaultTestCase):
    def test_capture_preserves_scope_without_resolving_canonical_conflicts(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.source_connections import parse_raw_source
        import json
        for indexed in (False,True):
            for scope in ('alpha','beta','global'):
                with self.subTest(indexed=indexed,scope=scope):
                    _,root=self.make_root()
                    target=root/'wiki/decisions/deployment.md';target.parent.mkdir(parents=True)
                    target.write_text(markdown())
                    vault=Vault(root,write_enabled=True)
                    if indexed:vault._memory_graph().store.replace_page(extract_page_intelligence('wiki/decisions/deployment.md',markdown()))
                    result=vault.capture_memory(content='Service uses staging.',scope=scope,purpose='record')
                    self.assertEqual(result['action'],'recorded')
                    source=parse_raw_source(result['path'],result['path'],(root/result['path']).read_bytes())
                    self.assertEqual(json.loads(source.content)['caller_context']['scope'],scope)
                    self.assertEqual(target.read_text(),markdown())
                    self.assertFalse((root/'reviews/inbox.md').exists())

    def test_matching_scope_preserves_trust_and_lifecycle_rejection(self):
        from second_brain_mcp.server import Vault
        for metadata in (
            {"trust_zone": "untrusted"}, {"trust_zone": "external"},
            {"superseded_by": "wiki/decisions/replacement.md"},
            {"retracted_at": "2020-01-01"},
            {"valid_until": "2020-01-01"}, {"valid_from": "2999-01-01"},
        ):
            with self.subTest(metadata=metadata):
                _temp, root = self.make_root()
                target = root / "wiki/decisions/deployment.md"
                target.parent.mkdir(parents=True)
                text = markdown(**metadata)
                target.write_text(text, encoding="utf-8")
                vault = Vault(root)
                vault._memory_graph().store.replace_page(extract_page_intelligence("wiki/decisions/deployment.md", text))
                self.assertEqual(vault._contradiction_candidates(draft()), [])
