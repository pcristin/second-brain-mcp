"""Regression cases use fixed ranked responses so every raw rank is known."""
import json
from pathlib import Path
import tempfile
import unittest

from scripts import eval_recall, eval_semantic


class RankedResults:
    def __init__(self, responses):
        self.responses = responses

    def recall_context(self, query, **options):
        return {"recommended_context": self.responses[query]}


def question(name, paths, terms=()):
    return {"id": name, "query": name, "expected_paths": paths, "expected_terms": list(terms)}


class RetrievalMetricsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "wiki").mkdir()
        (self.root / "wiki/a.md").write_text("# Amber clock\nWind the amber clock every Friday.\n")

    def score(self, cases, responses, limit=5):
        return eval_recall.evaluate_dataset(self.root, RankedResults(responses), cases, limit, "test")

    def test_repeating_one_of_two_pages_never_gives_full_recall(self):
        case = question("pair", ["wiki/a.md", "wiki/a.md", "wiki/b.md"])
        report = self.score([case], {"pair": [{"path": "wiki/a.md"}] * 3})
        for k in (1, 3, 5):
            with self.subTest(k=k):
                self.assertEqual(report[f"recall_at_{k}"], 0.5)
                self.assertEqual(report[f"hit_at_{k}"], 1.0)
                self.assertEqual(report[f"coverage_at_{k}"], 0.0)
                self.assertEqual(report[f"mrr_at_{k}"], 1.0)

    def test_first_hit_at_four_is_outside_three_even_with_duplicate_distractors(self):
        rows = [{"path": "wiki/distractor.md"}] * 3 + [{"path": "wiki/a.md"}, {"path": "wiki/b.md"}]
        report = self.score([question("late", ["wiki/a.md", "wiki/b.md"])], {"late": rows})
        self.assertEqual(report["recall_at_3"], 0.0)
        self.assertEqual(report["hit_at_3"], 0.0)
        self.assertEqual(report["mrr_at_3"], 0.0)
        self.assertEqual(report["mrr_at_5"], 0.25)
        self.assertEqual(report["coverage_at_5"], 1.0)
        self.assertEqual(report["cases"][0]["reciprocal_rank_at_5"], 0.25)

    def test_smaller_budget_does_not_claim_larger_cutoffs(self):
        report = self.score([question("short", ["wiki/a.md"])],
                            {"short": [{"path": "other"}] * 2 + [{"path": "wiki/a.md"}]}, limit=2)
        self.assertNotIn("recall_at_3", report)
        self.assertNotIn("hit_at_5", report)
        self.assertEqual(report["mrr"], 0.0)
        self.assertEqual(report["cases"][0]["top_paths"], ["other", "other"])

    def test_empty_results_are_misses_only_for_answerable_queries(self):
        cases = [question("hit", ["wiki/a.md"]), question("miss", ["wiki/a.md"]),
                 question("unknown", []), question("spurious", [])]
        report = self.score(cases, {"hit": [{"path": "wiki/a.md"}], "miss": [], "unknown": [],
                                    "spurious": [{"path": "wiki/a.md"}]})
        self.assertEqual(report["recall_at_1"], 0.5)
        self.assertEqual(report["mrr_at_5"], 0.5)
        self.assertEqual(report["answerable_count"], 2)
        self.assertEqual(report["no_answer"], {
            "case_count": 2, "false_positives": 1, "abstentions": 1, "inconclusive": 0,
        })
        self.assertFalse(report["cases"][1]["coverage_at_5"])
        self.assertEqual(report["cases"][2]["outcome"], "abstention")
        self.assertEqual(report["cases"][3]["outcome"], "false_positive")

    def test_no_answer_only_has_no_positive_denominator(self):
        report = self.score([question("unknown", [])], {"unknown": []})
        self.assertIsNone(report["recall_at_1"])
        self.assertIsNone(report["mrr"])
        self.assertEqual(report["no_answer"]["abstentions"], 1)

    def test_degraded_empty_retrieval_cannot_pass_as_abstention(self):
        class Degraded:
            def recall_context(self, query, **options):
                return {"recommended_context": [], "degraded": True, "degraded_reasons": ["timeout"]}

        report = eval_recall.evaluate_dataset(self.root, Degraded(), [question("unknown", [])], 5, "test")
        self.assertEqual(report["no_answer"]["abstentions"], 0)
        self.assertEqual(report["no_answer"]["inconclusive"], 1)
        self.assertFalse(report["passed"])

    def test_no_answer_false_positive_fails_even_when_all_positive_cases_pass(self):
        report = self.score([question("hit", ["wiki/a.md"]), question("unknown", [])],
                            {"hit": [{"path": "wiki/a.md"}], "unknown": [{"path": "wiki/b.md"}]})
        self.assertTrue(report["hit_at_1"])
        self.assertFalse(report["passed"])

    def test_invalid_labels_do_not_convert_to_negative_controls(self):
        for bad in (question("bad", [], ["orphan"]), question("bad", ""), question("bad", [""])):
            with self.subTest(case=bad), self.assertRaises(ValueError):
                self.score([bad], {"bad": []})

    def test_full_page_does_not_drop_non_latin_words_from_mixed_language_terms(self):
        case = question("clock", ["wiki/a.md"], ["запас Friday"])
        report = self.score([case], {"clock": [{"path": "wiki/a.md"}]})
        self.assertFalse(report["expected_terms_at_1"])

    def test_support_does_not_match_inside_another_word_or_version(self):
        for phrase, wrong in (("valid embeddings", "invalid embeddings"), ("v1", "v10"),
                              ("лён", "клён"), ("clock", "clockwork")):
            with self.subTest(phrase=phrase):
                case = question("term", ["wiki/a.md"], [phrase])
                (self.root / "wiki/a.md").write_text(wrong)
                report = self.score([case], {"term": [{"path": "wiki/a.md", "snippet": wrong}]})
                self.assertEqual(report["excerpt_terms_at_1"], 0)
                self.assertEqual(report["expected_terms_at_1"], 0)

    def test_excerpt_phrase_cannot_span_passages_but_accepts_case_and_whitespace(self):
        case = question("clock", ["wiki/a.md"], ["amber clock"])
        rows = [{"path": "wiki/a.md", "snippet": "amber", "additional_excerpt": "clock"},
                {"path": "wiki/a.md", "snippet": "(Amber\nCLOCK)."}]
        report = self.score([case], {"clock": rows})
        self.assertEqual(report["excerpt_terms_at_1"], 0)
        self.assertEqual(report["excerpt_terms_at_3"], 1)

    def test_later_dataset_failure_still_blocks_release(self):
        cases = self.root / "cases.jsonl"
        cases.write_text(json.dumps(question("Celadon inlet", ["wiki/b.md"])) + "\n")
        extra = self.root / "fixtures"
        (extra / "wiki").mkdir(parents=True)
        (extra / "wiki/b.md").write_text("# Celadon inlet\nCeladon inlet is open on Sunday.\n")
        report = eval_recall.evaluate(self.root, cases, 5, extra)
        self.assertFalse(report["passed"])
        self.assertEqual([run.get("passed") for run in report["datasets"]], [True, False])

    def test_only_returned_relevant_excerpts_can_supply_term_evidence(self):
        case = question("clock", ["wiki/a.md"], ["amber clock", "Friday"])
        rows = [{"path": "wiki/a.md", "snippet": "Amber clock", "title": "Friday"},
                {"path": "other", "snippet": "Friday: private distractor"},
                {"path": "wiki/a.md", "additional_excerpt": "every FRIDAY."}]
        report = self.score([case, question("unlabelled", ["wiki/b.md"])],
                            {"clock": rows, "unlabelled": []})
        self.assertTrue(report["cases"][0]["expected_terms_at_1"])
        self.assertEqual(report["excerpt_terms_at_1"], 0.0)
        self.assertEqual(report["excerpt_terms_at_3"], 1.0)
        self.assertEqual(report["term_case_count"], 1)
        self.assertNotIn("private distractor", json.dumps(report))
        self.assertNotIn("every FRIDAY", json.dumps(report))

    def test_full_page_release_requirement_is_independent_of_excerpt_support(self):
        cases = self.root / "cases.jsonl"
        case = question("Amber clock", ["wiki/a.md", "wiki/b.md"], ["Friday"])
        cases.write_text(json.dumps(case) + "\n")
        report = eval_recall.evaluate(self.root, cases, 5, self.root / "no-fixtures")
        self.assertTrue(report["passed"])
        self.assertEqual(report["recall_at_1"], 0.5)
        self.assertEqual(report["hit_at_1"], 1.0)
        self.assertEqual(report["schema_version"], 2)
        case["expected_terms"] = ["absent"]
        cases.write_text(json.dumps(case) + "\n")
        self.assertFalse(eval_recall.evaluate(self.root, cases, 5, self.root / "no-fixtures")["passed"])

    def test_semantic_fixture_uses_same_scoring_and_preserves_lineage_gate(self):
        cases = self.root / "cases.jsonl"
        cases.write_text(json.dumps(question("Amber clock", ["wiki/a.md", "wiki/b.md"])) + "\n")
        report = eval_semantic.evaluate(self.root, cases, 5, openai_client=eval_semantic.FixtureOpenAIClient())
        self.assertTrue(report["passed"])
        self.assertTrue(report["comparable"])
        for dataset in report["datasets"]:
            self.assertEqual(dataset["recall_at_3"], 0.5)
            self.assertEqual(dataset["hit_at_5"], 1.0)
            self.assertEqual(dataset["coverage_at_5"], 0.0)
