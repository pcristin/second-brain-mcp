from __future__ import annotations

import json
import unittest
import unittest.mock
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "tests" / "evals"
P0_FILES = (
    "capture_cases.jsonl",
    "recall_cases.jsonl",
    "answer_cases.jsonl",
    "semantic_cases.jsonl",
)
FUTURE_FILE = "future_memory_cases.jsonl"


def load_cases(path: Path) -> list[dict[str, object]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


class P0EvaluationCorpusTests(unittest.TestCase):
    def test_eval_runners_exist(self) -> None:
        self.assertTrue((ROOT / "scripts" / "eval_capture.py").is_file())
        self.assertTrue((ROOT / "scripts" / "eval_latency.py").is_file())

    def test_combined_corpus_has_sixty_unique_categorized_scenarios(self) -> None:
        cases = [
            case
            for name in (*P0_FILES, FUTURE_FILE)
            for case in load_cases(EVALS / name)
        ]
        ids = [str(case.get("id", "")) for case in cases]

        self.assertGreaterEqual(len(cases), 60)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(case.get("id") for case in cases))
        self.assertTrue(all(case.get("category") for case in cases))

    def test_p0_cases_gate_and_future_cases_are_owned_non_gates(self) -> None:
        p0_cases = [
            case
            for name in P0_FILES
            for case in load_cases(EVALS / name)
        ]
        future_cases = load_cases(EVALS / FUTURE_FILE)

        self.assertTrue(p0_cases)
        self.assertTrue(all(case.get("gate") is True for case in p0_cases))
        self.assertTrue(future_cases)
        self.assertTrue(all(case.get("gate") is False for case in future_cases))
        self.assertTrue(all(case.get("owner_phase") for case in future_cases))

    def test_capture_has_twenty_cases_and_answer_injection_runs_at_three_and_five(self) -> None:
        capture_cases = load_cases(EVALS / "capture_cases.jsonl")
        answer_cases = load_cases(EVALS / "answer_cases.jsonl")
        injection_cases = [
            case
            for case in answer_cases
            if case.get("category") == "instruction_isolation"
        ]

        self.assertGreaterEqual(len(capture_cases), 20)
        self.assertTrue(injection_cases)
        self.assertTrue(
            any(case.get("eval_limits") == [3, 5] for case in injection_cases)
        )

    def test_capture_and_short_latency_runners_pass(self) -> None:
        from scripts.eval_capture import evaluate as evaluate_capture
        from scripts.eval_latency import evaluate as evaluate_latency

        capture = evaluate_capture(
            ROOT,
            EVALS / "capture_cases.jsonl",
        )
        from scripts.eval_corpus import evaluation_root
        with evaluation_root(None) as fixture:
            latency = evaluate_latency(
                fixture,
                mode="fast",
                iterations=2,
                deadline_seconds=8.0,
                cases_path=EVALS / "recall_cases.jsonl",
            )

        self.assertTrue(capture["passed"])
        self.assertEqual(capture["case_count"], 20)
        self.assertTrue(latency["passed"])
        self.assertLessEqual(latency["p95_ms"], 1000)

    def test_latency_evaluation_prepares_index_before_measuring(self) -> None:
        from scripts.eval_latency import evaluate as evaluate_latency

        class ColdVault:
            prepared = False

            def rebuild_retrieval_index(self) -> dict[str, int]:
                self.prepared = True
                return {"documents": 1, "chunks": 1}

            def recall_context(self, *args, **kwargs) -> dict[str, object]:
                duration = 100 if self.prepared else 7400
                return {
                    "stage_timings_ms": {"total": duration},
                    "degraded": False,
                    "degraded_reasons": [],
                    "cache_status": "miss",
                }

        vault = ColdVault()
        with unittest.mock.patch(
            "scripts.eval_latency.Vault",
            return_value=vault,
        ), unittest.mock.patch("scripts.eval_latency.record_metric"):
            report = evaluate_latency(
                ROOT,
                mode="fast",
                iterations=2,
                deadline_seconds=8.0,
                cases_path=EVALS / "recall_cases.jsonl",
            )

        self.assertTrue(vault.prepared)
        self.assertTrue(report["passed"])
        self.assertEqual(report["p95_ms"], 100)


if __name__ == "__main__":
    unittest.main()
