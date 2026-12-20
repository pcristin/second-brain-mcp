import unittest
from pathlib import Path

from scripts.eval_memory_p1 import evaluate, load_cases


class P1EvaluationTests(unittest.TestCase):
    def test_dataset_is_large_and_covers_memory_loop_risks(self):
        root = Path(__file__).resolve().parents[1]
        cases = load_cases(root / "tests/evals/p1_memory_cases.jsonl")

        self.assertGreaterEqual(len(cases), 40)
        self.assertTrue(
            {
                "temporal_state",
                "people",
                "goals",
                "preferences",
                "procedures",
                "graph_traversal",
                "provenance",
                "lineage",
                "trust",
                "poisoning",
                "retraction",
                "forgetting",
                "reranker_recovery",
            }.issubset({case["category"] for case in cases})
        )

    def test_all_p1_memory_evaluation_cases_pass(self):
        root = Path(__file__).resolve().parents[1]

        report = evaluate(root / "tests/evals/p1_memory_cases.jsonl")

        self.assertTrue(report["passed"])
        self.assertEqual(report["passed_cases"], report["case_count"])
        self.assertEqual(report["failed_cases"], 0)


if __name__ == "__main__":
    unittest.main()
