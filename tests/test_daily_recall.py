"""Frozen realistic recall regressions, with no private memory or provider calls."""
import unittest
import contextlib
import io
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from scripts.eval_daily_recall import FIXTURE, evaluate
from second_brain_mcp.recall_fusion import fuse_recall_evidence


class DailyRecallTests(unittest.TestCase):
    def with_cases(self, cases):
        fixture = json.loads(FIXTURE.read_text())
        fixture["cases"] = cases
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "daily.json"
            path.write_text(json.dumps(fixture))
            with patch("scripts.eval_daily_recall.FIXTURE", path):
                return evaluate()

    def test_daily_empty_suite_cannot_pass(self):
        self.assertFalse(self.with_cases([])["passed"])

    def test_daily_respects_case_cutoff_beyond_report_columns(self):
        case = {"id": "pair", "expected": ["shelf", "kiln"], "k": 2,
                "query": "Kestrel violet glaze shelf labels and kiln booking length"}
        report = self.with_cases([case, {**case, "k": 1, "id": "short"}])
        self.assertEqual([row["passed"] for row in report["cases"]], [True, False])

    def test_daily_unanswerable_case_with_results_is_a_false_positive(self):
        report = self.with_cases([{"id": "negative", "expected": [], "k": 3,
                                   "query": "Kestrel kiln booking length"}])
        self.assertEqual(report["no_answer"]["false_positives"], 1)
        self.assertFalse(report["passed"])

    def test_release_recall_gate_fails_when_daily_regressions_fail(self):
        from scripts import eval_recall
        with patch("sys.argv", ["eval_recall.py"]), \
                patch.object(eval_recall, "evaluate", return_value={"passed": True}), \
                patch("scripts.eval_daily_recall.evaluate", return_value={"passed": False}), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(eval_recall.main(), 1)

    def test_daily_queries_find_specific_policies_and_preserve_history_and_scope(self):
        report = evaluate()
        for case in report["cases"]:
            with self.subTest(case=case["id"]):
                self.assertTrue(case["passed"], case)
        pair = next(case for case in report["cases"] if case["id"] == "combined-policy")
        self.assertEqual(pair.get("recall_at_1"), 0.5)
        self.assertFalse(pair["coverage_at_1"])
        self.assertTrue(pair["coverage_at_3"])
        self.assertEqual(report["coverage_at_5"], 1.0)

    def test_independent_entities_count_but_repeated_project_membership_does_not(self):
        # The storage policy matches both the project and embedding-cache
        # entities. A generic provider page has a stronger lexical/title match
        # but does not answer the storage question.
        provider = {"path": "wiki/provider.md"}
        storage = {"path": "wiki/storage.md", "entity_score": 2}
        sources = [
            ("lexical", [provider], 1.0),
            ("entity", [storage], 1.4),
            ("type", [storage], 1.0),
            ("graph", [provider, storage], 0.5),
            ("title", [provider, storage], 0.75),
        ]
        fused = fuse_recall_evidence(sources)
        self.assertGreater(fused["wiki/storage.md"]["score"], fused["wiki/provider.md"]["score"])
        storage["entity_score"] = 1
        fused = fuse_recall_evidence(sources)
        self.assertGreater(fused["wiki/provider.md"]["score"], fused["wiki/storage.md"]["score"])
