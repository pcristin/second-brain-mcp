"""Versioned SLO policy and live classification tests."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path


class SloPolicyTests(unittest.TestCase):
    def test_ci_benchmark_uses_populated_temporary_corpus_without_app_metrics(self):
        from scripts.eval_latency import evaluate as evaluate_latency
        from scripts.eval_slo_policy import evaluate

        seen = []
        repository = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary:
            app = Path(temporary)
            (app/'config').mkdir()
            (app/'tests'/'evals').mkdir(parents=True)
            shutil.copy2(repository/'config'/'slo-policy-v1.json', app/'config'/'slo-policy-v1.json')
            shutil.copy2(repository/'tests'/'evals'/'recall_cases.jsonl', app/'tests'/'evals'/'recall_cases.jsonl')

            def measured_latency(root, **kwargs):
                self.assertNotEqual(root, app)
                self.assertTrue((root/'wiki'/'decisions'/'demo-stdio-cache.md').is_file())
                self.assertGreater(len(list((root/'wiki').rglob('*.md'))), 4)
                seen.append(root)
                kwargs['iterations'] = 1
                return evaluate_latency(root, **kwargs)

            result = evaluate(app, latency_evaluator=measured_latency)
            self.assertTrue(result['passed'])
            sample = result["benchmarks"]["balanced"]
            self.assertTrue(sample["passed"])
            self.assertEqual(sample["degradation_rate"], 0)
            self.assertEqual(sample["completed_balanced"], 1)
            self.assertNotIn("error", sample["cache_rates"])
            self.assertEqual(result['corpus'], 'synthetic')
            self.assertGreater(result['corpus_document_count'], 4)
            self.assertEqual(len(seen), 2)
            self.assertTrue(all(not root.exists() for root in seen))
            self.assertEqual({path.relative_to(app).as_posix() for path in app.rglob('*') if path.is_file()},
                {'config/slo-policy-v1.json', 'tests/evals/recall_cases.jsonl'})

    def test_balanced_fixture_is_offline_isolated_and_fails_without_reranking(self):
        from unittest.mock import patch
        from scripts.eval_latency import LatencyFixture, evaluate
        from scripts.eval_corpus import EVAL_ROOT, evaluation_root

        with evaluation_root(None) as root, patch("urllib.request.urlopen", side_effect=AssertionError):
            args = dict(mode="balanced", iterations=1, deadline_seconds=8,
                        cases_path=EVAL_ROOT / "recall_cases.jsonl")
            self.assertTrue(evaluate(root, **args)["passed"])
            with patch.object(LatencyFixture, "rerank_results", None):
                result = evaluate(root, **args)
            self.assertFalse(result["passed"])
            self.assertEqual(result["completed_balanced"], 0)
            self.assertFalse((root / ".second-brain-cache" / "retrieval.sqlite3").exists())

    def test_ci_benchmark_rejects_missing_expected_evidence_before_timing(self):
        from scripts.eval_slo_policy import evaluate
        from second_brain_mcp.slo_policy import load_policy

        with tempfile.TemporaryDirectory() as temporary:
            app = Path(temporary)
            (app/'config').mkdir()
            (app/'config'/'slo-policy-v1.json').write_text(json.dumps(load_policy()))
            (app/'tests'/'evals').mkdir(parents=True)
            (app/'tests'/'evals'/'recall_cases.jsonl').write_text(json.dumps({
                'id':'missing', 'gate':True, 'query':'missing evidence',
                'expected_paths':['wiki/missing.md']})+'\n')

            def must_not_benchmark(*_args, **_kwargs):
                self.fail('benchmark ran without expected evidence')

            with self.assertRaisesRegex(ValueError, 'expected'):
                evaluate(app, latency_evaluator=must_not_benchmark)

    def test_runtime_contracts_report_sdk_protocol_surface(self) -> None:
        from second_brain_mcp.slo_policy import runtime_contracts

        contracts = runtime_contracts()

        self.assertEqual(contracts["server_version"], "0.9.0")
        self.assertEqual(contracts["protocol_version"], "2026-07-28")
        self.assertEqual(
            contracts["supported_protocol_versions"],
            [
                "2024-11-05",
                "2025-03-26",
                "2025-06-18",
                "2025-11-25",
                "2026-07-28",
            ],
        )

    def test_default_policy_pins_runtime_contracts(self) -> None:
        from second_brain_mcp.slo_policy import (
            load_policy,
            runtime_contracts,
            validate_policy,
        )

        policy = load_policy()

        validate_policy(policy)
        self.assertEqual(
            policy["runtime_contracts"],
            runtime_contracts(),
        )
        self.assertEqual(policy["metrics_schema_version"], "1")
        self.assertEqual(policy["rolling_window_size"], 1000)

    def test_policy_rejects_incomplete_budget_schema(self) -> None:
        from second_brain_mcp.slo_policy import load_policy, validate_policy

        policy = json.loads(json.dumps(load_policy()))
        del policy["live_slos"]["fast_recall"]["p95_ms_max"]

        with self.assertRaisesRegex(ValueError, "budget"):
            validate_policy(policy)

    def test_policy_rejects_invalid_version(self) -> None:
        from second_brain_mcp.slo_policy import load_policy, validate_policy

        policy = json.loads(json.dumps(load_policy()))
        policy["policy_version"] = ""

        with self.assertRaisesRegex(ValueError, "version"):
            validate_policy(policy)

    def test_passing_metrics_classify_every_live_check(self) -> None:
        from second_brain_mcp.slo_policy import evaluate_metrics, load_policy

        metrics = self.metrics_fixture(
            fast_count=100,
            fast_p95=900,
            fast_p99=1800,
            balanced_count=20,
            balanced_p95=4500,
            balanced_degraded=1,
            capture_total=100,
            capture_outcomes={
                "created": 80,
                "appended": 10,
                "routed_review": 9,
                "rejected_validation": 1,
            },
        )

        result = evaluate_metrics(load_policy(), metrics)

        self.assertEqual(result["status"], "passing")
        self.assertEqual(result["summary"], {
            "passing": 5,
            "failing": 0,
            "insufficient_data": 0,
        })
        self.assertEqual(
            result["checks"]["capture.accepted_rate"]["observed"],
            0.99,
        )

    def test_failures_override_insufficient_checks(self) -> None:
        from second_brain_mcp.slo_policy import evaluate_metrics, load_policy

        metrics = self.metrics_fixture(
            fast_count=100,
            fast_p95=1001,
            fast_p99=1900,
            balanced_count=5,
            balanced_p95=100,
            balanced_degraded=0,
            capture_total=2,
            capture_outcomes={"created": 2},
        )

        result = evaluate_metrics(load_policy(), metrics)

        self.assertEqual(result["status"], "failing")
        self.assertEqual(
            result["checks"]["recall.fast.p95_ms"]["state"],
            "failing",
        )
        self.assertEqual(
            result["checks"]["recall.balanced.p95_ms"]["state"],
            "insufficient_data",
        )

    def test_metrics_status_is_versioned_and_private_safe(self) -> None:
        from second_brain_mcp.metrics import metrics_status, record_metric

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            record_metric(
                root,
                "tool_call",
                tool="recall_context",
                ok=True,
                duration_ms=20,
                mode="fast",
                query="private SLO query",
                content="private SLO content",
            )
            status = metrics_status(root)

        self.assertEqual(status["schema_version"], "1")
        self.assertEqual(
            status["slo"]["status"],
            "insufficient_data",
        )
        serialized = json.dumps(status["slo"])
        self.assertNotIn("private SLO query", serialized)
        self.assertNotIn("private SLO content", serialized)

    def test_default_release_gates_match_policy(self) -> None:
        from scripts.verify_release_candidate import DEFAULT_GATES
        from second_brain_mcp.slo_policy import load_policy

        self.assertEqual(
            [gate.name for gate in DEFAULT_GATES],
            load_policy()["required_release_gates"],
        )

    def test_clean_export_evaluator_applies_ci_budgets(self) -> None:
        from scripts.eval_slo_policy import evaluate

        calls = []

        def fake_latency(root, **kwargs):
            calls.append((root, kwargs))
            if kwargs["mode"] == "fast":
                return {
                    "mode": "fast",
                    "passed": True,
                    "p95_ms": 900,
                    "p99_ms": 1900,
                    "max_ms": 1900,
                }
            return {
                "mode": "balanced",
                "passed": True,
                "p95_ms": 4000,
                "p99_ms": 7000,
                "max_ms": 8000,
            }

        root = Path(__file__).resolve().parents[1]
        result = evaluate(root, latency_evaluator=fake_latency)

        self.assertTrue(result["passed"])
        self.assertEqual(result["policy_version"], "2026-12-18.1")
        self.assertEqual([call[1]["mode"] for call in calls], ["fast", "balanced"])
        self.assertEqual(calls[0][1]["iterations"], 10)
        self.assertEqual(calls[1][1]["iterations"], 3)

    def test_quick_failed_or_missing_benchmark_cannot_pass_release(self):
        from scripts.eval_slo_policy import evaluate

        for mode in ("fast", "balanced"):
            for verdict in (False, None, 1):
                def failed(_root, **kwargs):
                    report = dict(mode=kwargs["mode"], p95_ms=2, p99_ms=3, max_ms=4, passed=True)
                    if kwargs["mode"] == mode:
                        if verdict is None:
                            report.pop("passed")
                        else:
                            report["passed"] = verdict
                    return report
                result = evaluate(Path(__file__).resolve().parents[1], latency_evaluator=failed)
                self.assertFalse(result["passed"], (mode, verdict))
                self.assertEqual(result["checks"][f"ci.{mode}.passed"]["state"], "failing")

    def test_clean_export_evaluator_fails_latency_budget(self) -> None:
        from scripts.eval_slo_policy import evaluate

        def slow_latency(_root, **kwargs):
            return {
                "mode": kwargs["mode"],
                "p95_ms": 1001,
                "p99_ms": 2001,
                "max_ms": 8251,
            }

        result = evaluate(
            Path(__file__).resolve().parents[1],
            latency_evaluator=slow_latency,
        )

        self.assertFalse(result["passed"])
        self.assertEqual(
            result["checks"]["ci.fast.p95_ms"]["state"],
            "failing",
        )

    def test_clean_export_evaluator_rejects_missing_latency_metrics(self) -> None:
        from scripts.eval_slo_policy import evaluate

        result = evaluate(
            Path(__file__).resolve().parents[1],
            latency_evaluator=lambda _root, **_kwargs: {},
        )

        self.assertFalse(result["passed"])
        self.assertEqual(
            result["checks"]["ci.fast.p95_ms"]["state"],
            "failing",
        )

    @staticmethod
    def metrics_fixture(
        *,
        fast_count: int,
        fast_p95: int,
        fast_p99: int,
        balanced_count: int,
        balanced_p95: int,
        balanced_degraded: int,
        capture_total: int,
        capture_outcomes: dict[str, int],
    ) -> dict:
        return {
            "latency": {
                "recall_by_mode": {
                    "fast": {
                        "count": fast_count,
                        "p50_ms": fast_p95,
                        "p95_ms": fast_p95,
                        "p99_ms": fast_p99,
                    },
                    "balanced": {
                        "count": balanced_count,
                        "p50_ms": balanced_p95,
                        "p95_ms": balanced_p95,
                        "p99_ms": balanced_p95,
                    },
                }
            },
            "recall_degradations": {
                "total": balanced_degraded,
                "by_mode": {"balanced": balanced_degraded},
                "by_reason": {},
            },
            "capture_outcomes": {
                "total": capture_total,
                "by_outcome": capture_outcomes,
            },
        }


if __name__ == "__main__":
    unittest.main()
