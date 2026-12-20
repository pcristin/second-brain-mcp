"""Selection must precede screening, without losing related evidence or stale guards."""

import json
import os
from unittest.mock import patch

from second_brain_mcp import local_reranker
from second_brain_mcp.reranker import RerankResult
from second_brain_mcp.schema_validation import validate_schema
from second_brain_mcp.tool_contracts import output_schema_for
from test_luna_answers import LunaAnswerCase


class AnswerSelectionTests(LunaAnswerCase):
    question = "When does the gallery open in release 92ceb7a?"

    def setUp(self):
        super().setUp()
        flags = patch.dict(
            os.environ,
            SECOND_BRAIN_LOCAL_RERANK_DIR="/fixture",
            SECOND_BRAIN_ANSWER_SELECTION="1",
        )
        flags.start()
        self.addCleanup(flags.stop)
        self.write(self.path, "Release 92ceb7a. Gallery opens at noon.")
        self.scores = {self.path: 0.99}
        self.side = self.add("launch", "Weather at the launch site.", 0.001)
        self.near = self.add("museum", "Summer hours for the exhibition.", 0.25)
        self.extra = self.add("other", "Release notes for the unrelated hiking app.", 0.001)
        rank = patch.object(local_reranker, "score", side_effect=self.rank)
        self.rank_call = rank.start()
        self.addCleanup(rank.stop)

    def add(self, name, body, score):
        path = f"wiki/decisions/{name}.md"
        self.items.append(dict(path=path, title=name, snippet=body, rank_signals=["lexical"]))
        self.write(path, body)
        self.scores[path] = score
        return path

    def rank(self, query, items, timeout_seconds):
        return RerankResult(dict(self.scores), "succeeded")

    def ask(self, **kwargs):
        return self.vault.answer_context(self.question, **kwargs)

    def restricted(self, text):
        self.write(self.extra, "---\ntype: decision\nprivacy: sensitive\n---\n" + text)

    def test_off_topic_results_are_filtered_equally_before_screening(self):
        for privacy in ("personal", "sensitive"):
            with self.subTest(privacy=privacy):
                self.write(self.extra, f"---\nprivacy: {privacy}\n---\nA hiking app release.")
                self.calls.clear()
                result = self.ask()
                self.assertEqual("answered", result["status"])
                self.assertEqual([self.path, self.near], result["top_candidate_paths"])
                self.assertEqual(2, len(self.calls))
                for request in self.calls:
                    records = json.loads(request["input"])["records"]
                    self.assertEqual(2, len(records))
                    self.assertIn("exhibition", records[1]["preview"])
                    self.assertNotIn("hiking", request["input"])
                self.assertEqual(2, result["verification"]["coverage"]["examined_sources"])
                self.assertEqual({"considered": 4, "retained": 2}, result.get("local_selection"))
                validate_schema(result, output_schema_for("answer_context"))

    def test_off_topic_identifiers_are_removed_without_backfilling_new_hits(self):
        for i in range(4):
            self.add("weather-" + str(i), "Storms in the hills.", 0.001)
        self.add("unrelated", "Beyond the evidence limit.", 0.99)
        self.scores.pop(self.items[-1]["path"])
        a = self.ask()
        self.assertEqual("answered", a["status"])
        self.assertEqual({"considered": 8, "retained": 2}, a.get("local_selection"))
        self.assertNotIn("Beyond", json.dumps(self.calls))
        self.assertNotIn("Beyond", json.dumps(a))

    def test_related_restriction_never_reveals_selection_details(self):
        self.restricted("Release 92ceb7a is delayed.")
        a = self.ask()
        self.assertEqual("missing_context", a["status"])
        self.assertFalse(self.calls + self.jev.calls)
        self.assertNotIn("local_selection", a)
        self.assertNotIn(self.extra, json.dumps(a))

    def test_low_scoring_counterevidence_is_still_checked(self):
        self.write(self.extra, "Version 92CEB7A2fb9. Starts at 3pm.")
        self.check["agreement"] = "conflict"
        result = self.ask()
        self.assertEqual("missing_context", result["status"])
        self.assertIn("3pm", self.calls[-1]["input"])
        self.assertEqual(["conflict"], result["verification"]["warnings"])

    def test_weak_but_potentially_relevant_sensitive_notes_still_block_every_call(self):
        for text in (
            "noise " * 900 + "Update on version 92CEB7A239b at the end.",
            "Correction. The time has changed.",
            "The gallery will open late for this release.",
            "See [[wiki/decisions/ice.md]] for details.",
            "See [[ice|our plan]] for details.",
            "Contradicts the earlier decision. Opening postponed to May.",
        ):
            with self.subTest(text=text[-40:]):
                self.calls.clear()
                self.restricted(text)
                self.assertEqual("missing_context", self.ask()["status"])
                self.assertFalse(self.calls + self.jev.calls)

    def test_explicit_protection_profile_and_secret_can_never_be_pruned(self):
        for text in (
            "---\ntrust_zone: protected\n---\nWeekend hike.",
            "---\nprivacy: private\n---\nWeekend hike.",
            "---\ntype: person\n---\nWeekend hike.",
            "Weekend hike.\n" + "sk-" + "b" * 24,
        ):
            self.write(self.extra, text)
            self.assertEqual("missing_context", self.ask()["status"])
            self.assertFalse(self.calls + self.jev.calls)

    def test_no_selection_for_unclear_or_failed_scoring(self):
        self.restricted("Hiking report.")
        for scores in ({}, {self.path: 1.0}, {**self.scores, self.path: 0.6},
                       {**self.scores, self.extra: float("nan")}):
            self.rank_call.side_effect = None
            self.rank_call.return_value = RerankResult(scores, "succeeded")
            self.assertEqual("missing_context", self.ask()["status"])
            self.assertFalse(self.calls + self.jev.calls)

    def test_change_to_omitted_hit_during_draft_invalidates_the_whole_answer(self):
        self.change = lambda call: self.restricted("Release 92ceb7a now starts later.")
        result = self.ask()
        self.assertEqual(["source_changed"], result["verification"]["warnings"])
        self.assertFalse(result["citations"])
        self.assertEqual(1, len(self.calls))

    def test_change_during_local_inference_prevents_first_provider_call(self):
        def change(*args, **kwargs):
            self.restricted("Release 92ceb7a now starts later.")
            return self.rank(*args, **kwargs)

        self.rank_call.side_effect = change
        result = self.ask()
        self.assertEqual(["source_changed"], result["verification"]["warnings"])
        self.assertFalse(self.calls + self.jev.calls)

    def test_agent_supplied_evidence_is_never_filtered(self):
        self.restricted("Weekend plans.")
        result = self.vault.verify_answer(
            self.question, [item["path"] for item in self.items],
            [{"text": "At noon.", "citation_paths": [self.path]}], complete_answer=True
        )
        self.assertEqual(["source_excluded"], result["warnings"])
        self.assertFalse(self.calls + self.jev.calls)
        self.rank_call.assert_not_called()

    def test_full_revision_keeps_abbreviated_matching_note(self):
        self.question = "When does the gallery open in release 92ceb7a123abc?"
        self.write(self.path, "Release 92ceb7a123abc. Gallery opens at noon.")
        self.restricted("The old build 92ceb7a has different hours.")
        self.assertEqual("missing_context", self.ask()["status"])
        self.assertFalse(self.calls + self.jev.calls)

    def test_technical_identifiers_in_metadata_also_retain_the_note(self):
        self.write(self.extra, "---\nprivacy: sensitive\nalias: 92ceb7a\n---\nNew hours.")
        self.assertEqual("missing_context", self.ask()["status"])
        self.assertFalse(self.calls + self.jev.calls)

    def test_identifier_across_hyphens_and_underscores_is_preserved(self):
        self.question = "When does the gallery_service open after the release?"
        self.write(self.path, "Release of gallery_service. Gallery opens at noon.")
        self.restricted("gallery-service will be closed all month.")
        self.assertEqual("missing_context", self.ask()["status"])
        self.assertFalse(self.calls + self.jev.calls)

    def test_scoped_lookups_timeouts_and_shadow_never_omit_candidates(self):
        self.restricted("Hiking.")
        self.assertEqual("missing_context", self.ask(page_types=["decision"])["status"])
        with patch.dict(os.environ, SECOND_BRAIN_ANSWER_PROVIDER="shadow"):
            self.assertEqual("missing_context", self.ask()["status"])
        self.rank_call.assert_not_called()
        self.rank_call.side_effect = None
        self.rank_call.return_value = RerankResult({}, "degraded", "deadline_exhausted")
        self.assertEqual("missing_context", self.ask()["status"])
        self.assertFalse(self.calls + self.jev.calls)

    def test_off_switch_ambiguous_request_and_explicit_date_preserve_all_hits(self):
        self.restricted("Hiking.")
        with patch.dict(os.environ, SECOND_BRAIN_ANSWER_SELECTION="0"):
            self.assertEqual("missing_context", self.ask()["status"])
        self.assertEqual("missing_context", self.ask(as_of="2026-05-01")["status"])
        self.assertEqual("missing_context", self.answer()["status"])
        self.assertFalse(self.calls + self.jev.calls)
        self.rank_call.assert_not_called()
