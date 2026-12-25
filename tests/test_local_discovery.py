"""Offline agent retrieval. The regular test environment has no model dependency."""

import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from second_brain_mcp import local_discovery as search
from second_brain_mcp import local_translation as translation
from second_brain_mcp.recall_enrichment import Hints, eligible, merge, supplement
from second_brain_mcp.recall_request import RecallRequest
from second_brain_mcp.schema_validation import validate_schema
from second_brain_mcp.tool_contracts import output_schema_for
from second_brain_mcp.tool_registry import build_tool_registry
from second_brain_mcp.vault import Vault


class LocalDiscoveryTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = "wiki/decisions/weekend.md"
        self.other = "wiki/decisions/library.md"
        self.text = "The museum closes at five."
        self.write(self.path, self.text)
        self.write(self.other, "Check the opening hours before visiting the local library.")
        self.vault = Vault(self.root, openai_enabled=False)
        self.vault.rebuild_retrieval_index()
        self.ask = build_tool_registry(self.vault)["recall_context"].invoke
        env = patch.dict(os.environ, {search.SETTING: str(self.root), translation.SETTING: ""})
        env.start()
        self.addCleanup(env.stop)
        self.search = patch.object(search, "lookup", return_value=([self.path], False))
        self.lookup = self.search.start()
        self.addCleanup(self.search.stop)

    def write(self, path, body, privacy="personal", meta=""):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(
            f"---\ntitle: {file.stem}\ntype: decision\nstatus: active\nprivacy: {privacy}\n{meta}---\n{body}"
        )
        return hashlib.sha256(file.read_bytes()).hexdigest()

    def test_agent_finds_cross_language_source_before_verification(self):
        q = "Когда закрывается музей?"
        raw = self.vault.recall_context(q, include_recent=False)
        self.lookup.assert_not_called()
        self.assertNotIn(self.path, [x["path"] for x in raw["recommended_context"]])
        result = self.ask({"query": q, "include_recent": False, "compact": True})
        validate_schema(result, output_schema_for("recall_context"))
        self.assertEqual(result["query"], q)
        self.assertEqual(self.path, result["recommended_context"][0]["path"])
        self.assertIn("museum", result["recommended_context"][0]["snippet"])
        self.assertIn("local_search", result["retrieval_selection"])
        self.assertEqual(result["mode_used"], "fast")
        self.assertNotIn("verified", result.get("verification", {}).get("status", ""))

    def test_query_hints_are_local_and_never_become_the_question(self):
        q = "Где узнать расписание?"
        with patch.object(translation, "keywords", return_value="library opening hours") as mt:
            result = self.ask({"query": q, "include_recent": False})
        self.assertEqual(q, result["query"])
        mt.assert_called_once()
        self.assertTrue(result["retrieval_selection"]["local_search"]["translated"])
        self.assertIn(self.other, [x["path"] for x in result["recommended_context"]])

    def test_unconfirmed_weak_matches_preserve_ordinary_search(self):
        self.lookup.return_value = ([self.path], True)
        q = "Где узнать расписание?"
        result = self.ask({"query": q, "include_recent": False})
        self.assertNotIn("local_search", result["retrieval_selection"])
        self.assertFalse(result["recommended_context"])
        with patch.object(translation, "keywords", return_value="library opening hours"):
            found = self.ask({"query": q, "include_recent": False})
        self.assertTrue(found["retrieval_selection"]["local_search"]["weak_match"])
        self.assertEqual([self.other], [x["path"] for x in found["recommended_context"]])

    def test_daemon_start_failure_keeps_index_retryable(self):
        index = search.Index()
        with patch.object(search.threading.Thread, "start", side_effect=RuntimeError):
            index.schedule(self.root, {self.path: "digest"}, "folder")
        self.assertTrue(index.status()["failed"])
        self.assertFalse(index.status()["refreshing"])

    def test_local_only_is_never_described_as_supersession(self):
        result = self.ask({"query": "Когда закрывается музей?", "include_recent": True})
        self.assertEqual("hybrid", result["mode"])
        self.assertNotIn("supersession", result["recommended_context"][0]["rank_signals"])

    def test_cold_index_and_native_failure_keep_lexical_results(self):
        self.lookup.return_value = ([], False)
        for failure in (None, Exception("native runtime failure")):
            self.lookup.side_effect = failure
            r = self.ask({"query": "museum weekend trip", "include_recent": False})
            self.assertEqual(self.path, r["recommended_context"][0]["path"])
            self.assertNotIn("local_search", r["retrieval_selection"])

    def test_no_expansion_for_explicit_filters_or_other_routes(self):
        for kw in (
            {"scope": "elsewhere"},
            {"as_of": "2025-02-03"},
            {"page_types": ["project"]},
            {"mode": "balanced"},
        ):
            self.ask(dict(query="museum weekend trip", include_recent=False, **kw))
        self.lookup.assert_not_called()
        for kw in ({"category": "travel"}, {"tags": ["train"]}, {"include_semantic": False}):
            self.assertFalse(eligible(RecallRequest("museum weekend trip", **kw)))
        with patch.dict(os.environ, {search.SETTING: ""}):
            self.ask({"query": "museum weekend trip"})
        self.lookup.assert_not_called()

    def test_stale_future_protected_sources_are_not_introduced(self):
        for meta in (
            "trust_zone: protected\n",
            "retracted_at: 2024-03-05\n",
            "valid_until: 2020-01-01\n",
            "valid_from: 2099-01-01\n",
        ):
            self.write(self.path, self.text, meta=meta)
            self.vault.rebuild_retrieval_index()
            got = self.ask({"query": "Когда закрывается музей?", "include_recent": False})
            self.assertNotIn(self.path, [x["path"] for x in got["recommended_context"]])

    def test_failure_or_unsupported_query_leaves_ordinary_recall(self):
        with patch.object(search, "lookup", side_effect=TimeoutError()):
            r = self.ask({"query": "museum weekend trip", "include_recent": False})
            self.assertEqual(self.path, r["recommended_context"][0]["path"])
        for q in ("", "ac23f631a", "a" * 500, "token: hidden", "What did I use to choose for lunch?"):
            self.assertFalse(eligible(RecallRequest(q)))

    def test_traversal_limit_cannot_restore_unresolved_metadata(self):
        from second_brain_mcp import recall_ranker

        original = recall_ranker.prepare_temporal_candidates

        def truncate(*args, **kwargs):
            result = original(*args, **kwargs)
            result["metadata_by_path"].pop(self.path, None)
            result["selection"]["current"] = []
            result["selection"]["warnings"].append("supersession_traversal_limit:64")
            return result

        with patch.object(recall_ranker, "prepare_temporal_candidates", side_effect=truncate):
            r = self.ask({"query": "Когда закрывается музей?", "include_recent": False})
        self.assertFalse(r["recommended_context"])
        self.assertIn("supersession_traversal_limit:64", r["temporal_warnings"])

    def test_compact_recall_supplements_the_passage_that_is_actually_shown(self):
        hours = "Exhibition hours change on weekends."
        rule = "Only with a ticket. Exhibition visitor admission closes at five."
        text = hours + " Parking is behind the building." * 30 + " " + rule
        digest = self.write(self.path, text)
        self.vault.rebuild_retrieval_index()
        args = {"query": "What are the exhibition hours for visitor admission?",
                "include_recent": False}
        full = self.ask(args)["recommended_context"][0]
        compact = self.ask(dict(args, compact=True))["recommended_context"][0]
        self.assertIn(rule, full["snippet"][:400])
        self.assertEqual(full["snippet_start"], compact["snippet_start"])
        self.assertEqual(full["snippet"][:480], compact["snippet"])
        self.assertIn(hours, compact["additional_excerpt"])
        self.assertNotIn(rule, compact["additional_excerpt"])
        self.assertIn(compact["additional_excerpt"], text)
        self.assertEqual(digest, compact["content_sha256"])

    def test_extra_excerpt_is_screened_literal_with_hash_and_retains_first_window(self):
        text = (
            "Exhibition visitor guide. "
            + "Old material. " * 100
            + "Exhibition visitor admission closes at five."
        )
        h = self.write(self.path, text)
        item = {
            "path": self.path,
            "title": "weekend",
            "snippet": text[:400],
            "temporal_state": "current",
            "status": "active",
        }
        result = {"recommended_context": [item], "query": "exhibition visitor admission"}
        supplement(self.root, result, {self.path: h})
        row = result["recommended_context"][0]
        self.assertIn("admission closes", row["additional_excerpt"])
        self.assertIn(row["additional_excerpt"], text)
        self.assertEqual(h, row["content_sha256"])
        self.assertEqual(text[:400], row["snippet"])
        for privacy in ("personal", "sensitive"):
            new = self.write(self.path, text + " changed", privacy)
            result["recommended_context"] = [
                {
                    "path": self.path,
                    "title": "weekend",
                    "snippet": text[:400],
                    "status": "active",
                    "temporal_state": "current",
                }
            ]
            supplement(self.root, result, {self.path: h if privacy == "personal" else new})
            self.assertNotIn("additional_excerpt", result["recommended_context"][0])

    def test_agreement_boosts_without_promoting_past_evidence(self):
        rows = [
            {
                "path": p,
                "score": 1 - i * 0.1,
                "rank_signals": [],
                "reason": "",
                "status": "active",
                "temporal_state": "current",
            }
            for i, p in enumerate(("one", "two", "three"))
        ]
        rows[-1]["temporal_state"] = "past"
        hints = Hints(["three", "two"], ["two"], True)
        out = merge(rows, hints, {"one", "two"})
        self.assertEqual("two", out[0]["path"])
        self.assertNotEqual("three", out[0]["path"])

    def test_index_reuses_only_the_same_content_and_drops_deleted_or_restricted(self):
        index = search.Index()
        h = self.write(self.path, self.text)
        bad = self.write(self.other, "private ledger", privacy="sensitive")
        with patch.object(search, "encode", return_value=[1.0]) as predictor:
            index.refresh(self.root, {self.path: h, self.other: bad}, object())
            self.assertEqual(1, predictor.call_count)
            self.assertEqual([self.path], list(index.current(self.root, {self.path: h})))
            self.assertEqual([], list(index.current(self.root, {self.path: "other"})))
            self.assertEqual([], list(index.current(self.root / "another", {self.path: h})))
            index.refresh(self.root, {self.path: h}, object())
            self.assertEqual(1, predictor.call_count)
            index.refresh(self.root, {}, object())
            self.assertFalse(index.current(self.root, {self.path: h}))

    def test_translated_search_terms_never_import_numeric_ids_or_paths(self):
        self.assertEqual(
            "delivery schedule",
            translation.terms(
                "Когда приедет PR 733?", "When delivery schedule PR 999 at /etc/secrets for host.tld?"
            ),
        )
        with patch.object(translation, "load") as mt:
            self.assertEqual("", translation.keywords("Where are the coffee shops?"))
            mt.assert_not_called()

    def test_corrupt_assets_fail_closed(self):
        self.assertIsNone(search.load(str(self.root)))
        self.assertIsNone(translation.load(str(self.root)))
