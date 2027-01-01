"""The retrieval gate protects each previously seen document and quote."""
from contextlib import redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import patch

from benchmarks.retrieval.metrics import score
from benchmarks.retrieval.report import case_digest
from scripts import eval_retrieval_regression as gate


A, B, C = (f"wiki/{n:016x}.md" for n in (1, 2, 3))
DIGESTS = {"corpus_manifest_sha256": "a" * 64, "query_sha256": "b" * 64}


def row(name, expected, hits, error=""):
    case = {
        "id": name, "topic": "moon", "category": "multi_page" if expected else "unanswerable",
        "expected_paths": expected,
        "evidence": [{"document_id": path[5:-3], "quote": "Blue triangles"} for path in expected],
    }
    return score(case, "second", 0, 0.0, [{"path": p, "passages": [s]} for p, s in hits], error=error)


class RegressionTests(unittest.TestCase):
    def setUp(self):
        self.rows = [row("garden", [A, B], [(B, "Blue triangles"), (A, "Blue triangles")]),
                     row("lamp", [C], []), row("unknown", [], [(A, "Blue triangles")])]
        self.reference = {
            **DIGESTS, "case_digest": case_digest(self.rows), "questions": 3, "k": 5,
            "characters_per_rank": 400, "missing_pages": [["lamp", C]],
            "missing_excerpts_on_hits": [], "negative_hits": ["unknown"],
        }

    def check(self, **changes):
        return gate.assess(self.rows, DIGESTS, self.reference | changes)

    def test_budgets_and_negative_hits_are_separate_from_success(self):
        self.rows.reverse()
        report = self.check()
        self.assertTrue(report["passed"])
        self.assertEqual(report["answerable"], 2)
        self.assertEqual(report["complete_pages"], 1)
        self.assertEqual(report["complete_excerpts"], 1)
        self.assertEqual(report["negative_questions"], 1)
        self.assertEqual(report["negative_hits"], 1)
        self.assertEqual(report["observed"], self.reference)
        self.assertEqual(report["diagnostics"], [])
        regression = self.check(negative_hits=[])
        self.assertFalse(regression["passed"])
        self.assertEqual(regression["diagnostics"], [
            {"id": "unknown", "ranks": [A], "evidence_ranks": None},
        ])
        self.rows[0] = row("unknown", [], [])
        self.assertTrue(self.check()["passed"])

    def test_same_pages_with_one_quote_outside_budget_fails_only_excerpts(self):
        self.rows[0] = row("garden", [A, B], [(A, "x" * 400 + " Blue triangles"), (B, "Blue triangles")])
        result = self.check()
        self.assertFalse(result["passed"])
        self.assertEqual(result["lost_pages"], [])
        self.assertEqual(result["lost_excerpts"], [["garden", A]])
        self.assertEqual(result["diagnostics"], [
            {"id": "garden", "ranks": [A, B], "evidence_ranks": [2]},
        ])
        self.assertEqual(result["complete_pages"], 1)
        self.assertEqual(result["complete_excerpts"], 0)
        self.assertTrue(self.check(missing_excerpts_on_hits=[["garden", A]])["passed"])
        self.assertNotIn("Blue triangles", json.dumps(result))

    def test_gains_cannot_cancel_a_lost_page_or_hide_a_partial_match(self):
        self.rows[0] = row("garden", [A, B], [(A, "Blue triangles")])
        self.rows[1] = row("lamp", [C], [(C, "Blue triangles")])
        result = self.check()
        self.assertEqual(result["complete_pages"], 1)
        self.assertEqual(result["complete_excerpts"], 1)
        self.assertEqual(result["lost_pages"], [["garden", B]])
        self.assertEqual(result["lost_excerpts"], [["garden", B]])
        self.assertEqual(result["diagnostics"], [
            {"id": "garden", "ranks": [A], "evidence_ranks": [1]},
        ])
        self.assertFalse(result["passed"])
        self.assertTrue(self.check(missing_pages=[["garden", B], ["lamp", C]])["passed"])
        self.rows[0] = row("garden", [A, B], [(B, "Blue triangles")])
        self.assertFalse(self.check(missing_pages=[["garden", B], ["lamp", C]])["passed"])

    def test_no_credit_for_failed_search_even_on_known_miss_or_negative(self):
        for index, error in ((1, "degraded"), (2, "timeout")):
            r = self.rows[index]
            self.rows[index] = row(r["id"], r["expected"], [], error)
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, r["id"]):
                self.check()
            self.rows[index] = r

    def test_no_changed_questions_duplicate_rows_or_invalid_matches(self):
        for change in ({"query_sha256": "c" * 64}, {"corpus_manifest_sha256": "c" * 64},
                       {"case_digest": "c" * 64}, {"questions": 2}, {"k": 6},
                       {"characters_per_rank": 401}, {"missing_pages": [["garden", C]]},
                       {"missing_excerpts_on_hits": [["lamp", C]]}, {"negative_hits": ["lamp"]},
                       {"missing_pages": [["lamp", C]] * 2}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.check(**change)
        self.rows[0]["evidence_ranks"] = [1, 1]
        with self.assertRaises(ValueError):
            self.check()
        self.rows[0] = self.rows[1]
        with self.assertRaises(ValueError):
            self.check()

    def test_cli_fails_closed_and_never_writes_the_baseline(self):
        before = gate.BASELINE.read_bytes()
        for outcome in ({"passed": True}, {"passed": False}, OSError("discard these details")):
            output = StringIO()
            with patch.object(gate, "evaluate", side_effect=[outcome]), redirect_stdout(output):
                status = gate.main()
            passed = isinstance(outcome, dict) and outcome["passed"]
            self.assertEqual(status, int(not passed))
            self.assertEqual(json.loads(output.getvalue())["passed"], passed)
            self.assertNotIn("discard these details", output.getvalue())
        self.assertEqual(gate.BASELINE.read_bytes(), before)
