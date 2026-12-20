from __future__ import annotations

import importlib.util
import importlib
import json
import os
import tempfile
import threading
from pathlib import Path
import unittest
from unittest.mock import patch

from second_brain_mcp.recall_service import RecallRequest, recall_context
from second_brain_mcp.server import Vault
from tests.test_recall_service import RecallFixture


def _profiler(unittest_case: unittest.TestCase):
    unittest_case.assertIsNotNone(
        importlib.util.find_spec("scripts.profile_recall"),
        "the scenario profiler module must be available",
    )
    return importlib.import_module("scripts.profile_recall")


class RecallProfileHarnessTests(unittest.TestCase):
    def test_profile_harness_module_is_available(self) -> None:
        _profiler(self)

    def test_fast_mode_never_calls_patched_provider(self) -> None:
        fixture = RecallFixture()
        with (
            patch.object(fixture, "embed_query", side_effect=AssertionError("provider called")) as embed,
            patch.object(fixture, "rerank", side_effect=AssertionError("provider called")) as rerank,
        ):
            result = recall_context(
                RecallRequest(query="deployment", mode="fast"),
                fixture.ports(),
            )
        self.assertEqual(result["mode_used"], "fast")
        embed.assert_not_called()
        rerank.assert_not_called()

    def test_real_balanced_profile_enables_openai(self) -> None:
        profiler = _profiler(self)
        with tempfile.TemporaryDirectory() as temporary:
            vault = profiler.make_profile_vault(
                Path(temporary), provider="real", mode="balanced"
            )
        self.assertTrue(vault.openai_enabled)

    def test_latency_evaluator_enables_openai_for_real_balanced_mode(self) -> None:
        from scripts import eval_latency

        vault_instances = []

        class FakeVault:
            def __init__(self, _root: Path, *, openai_enabled: bool) -> None:
                self.openai_enabled = openai_enabled
                vault_instances.append(self)

            def rebuild_retrieval_index(self) -> None:
                return None

            def recall_context(self, *_args, **_kwargs):
                return {
                    "stage_timings_ms": {"total": 120},
                    "degraded": False,
                    "degraded_reasons": [],
                    "cache_status": "hit",
                }

        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch.dict(os.environ, {"OPENAI_API_KEY": "unit-test-credential"}),
            patch.object(
                eval_latency,
                "load_cases",
                return_value=[{"gate": True, "uses_fixture": False, "query": "test query"}],
            ),
            patch.object(eval_latency, "Vault", FakeVault),
            patch.object(eval_latency, "record_metric"),
            ):
                report = eval_latency.evaluate(
                    Path(temporary),
                    mode="balanced",
                    iterations=1,
                    deadline_seconds=8.0,
                    cases_path=Path(temporary) / "cases.jsonl",
                    provider="real",
                )
        self.assertTrue(vault_instances[0].openai_enabled)
        self.assertEqual(report["provider"], "real")

    def test_balanced_latency_evaluator_enforces_real_release_targets(self) -> None:
        from scripts import eval_latency

        cases = [{"gate": True, "uses_fixture": False, "query": "test query"}]

        class FakeVault:
            samples: list[dict[str, object]] = []

            def __init__(self, _root: Path, *, openai_enabled: bool) -> None:
                self.openai_enabled = openai_enabled
                self.index = 0

            def rebuild_retrieval_index(self) -> None:
                return None

            def recall_context(self, *_args, **_kwargs):
                sample = self.samples[self.index]
                self.index += 1
                return {
                    "stage_timings_ms": {"total": sample["total_ms"]},
                    "degraded": sample["degraded"],
                    "degraded_reasons": [],
                    "cache_status": "hit",
                }

        with tempfile.TemporaryDirectory() as temporary:
            for label, samples in (
                (
                    "p95",
                    [{"total_ms": 5100, "degraded": False} for _ in range(20)],
                ),
                (
                    "degradation",
                    [
                        {"total_ms": 5000, "degraded": index < 2}
                        for index in range(20)
                    ],
                ),
                (
                    "inclusive-boundary",
                    [
                        {"total_ms": 5000, "degraded": index == 0}
                        for index in range(20)
                    ],
                ),
            ):
                with self.subTest(label=label):
                    FakeVault.samples = samples
                    with (
                        patch.dict(os.environ, {"OPENAI_API_KEY": "unit-test-credential"}),
                        patch.object(eval_latency, "load_cases", return_value=cases),
                        patch.object(eval_latency, "Vault", FakeVault),
                        patch.object(eval_latency, "record_metric"),
                    ):
                        report = eval_latency.evaluate(
                            Path(temporary),
                            mode="balanced",
                            iterations=20,
                            deadline_seconds=8.0,
                            cases_path=Path(temporary) / "cases.jsonl",
                            provider="real",
                        )
                    self.assertEqual(report["passed"], label == "inclusive-boundary")
                    if label == "degradation":
                        self.assertEqual(report["degradation_rate"], 0.10)
                    if label == "inclusive-boundary":
                        self.assertEqual(report["degradation_rate"], 0.05)

    def test_balanced_real_profile_enforces_p95_and_degradation_rate(self) -> None:
        profiler = _profiler(self)

        p95_failed, _ = profiler._acceptance(
            "balanced",
            "real",
            {"total": [5100.0] * 20},
            degraded_sample_count=0,
            sample_count=20,
        )
        degraded_failed, _ = profiler._acceptance(
            "balanced",
            "real",
            {"total": [5000.0] * 20},
            degraded_sample_count=2,
            sample_count=20,
        )
        at_limits, _ = profiler._acceptance(
            "balanced",
            "real",
            {"total": [5000.0] * 20},
            degraded_sample_count=1,
            sample_count=20,
        )
        below_limits, _ = profiler._acceptance(
            "balanced",
            "real",
            {"total": [0.0] * 20},
            degraded_sample_count=0,
            sample_count=20,
        )

        self.assertFalse(p95_failed)
        self.assertFalse(degraded_failed)
        self.assertTrue(at_limits)
        self.assertTrue(below_limits)

    def test_fast_acceptance_rejects_immediate_recall_error(self) -> None:
        profiler = _profiler(self)

        class FailedVault:
            def recall_context(self, *_args, **_kwargs):
                raise RuntimeError("recall failed immediately")

        stages = {stage: [] for stage in profiler.STAGE_NAMES}
        degraded = []
        reasons = {}
        caches = {}
        errors = {}
        profiler._record_sample(
            FailedVault(),
            "test query",
            "fast",
            stages,
            degraded,
            reasons,
            caches,
            errors,
        )
        successful = len(degraded) - sum(errors.values())
        passed, _ = profiler._acceptance(
            "fast",
            "fixture",
            stages,
            sample_count=len(degraded),
            requested_sample_count=1,
            successful_sample_count=successful,
            sample_error_count=sum(errors.values()),
        )

        self.assertEqual(errors, {"RuntimeError": 1})
        self.assertFalse(passed)

    def test_fast_acceptance_rejects_degraded_recall_result(self) -> None:
        profiler = _profiler(self)
        passed, _ = profiler._acceptance(
            "fast",
            "fixture",
            {"total": [10.0]},
            degraded_sample_count=1,
            sample_count=1,
            requested_sample_count=1,
            successful_sample_count=0,
        )

        self.assertFalse(passed)

    def test_fast_acceptance_rejects_controlled_refresh_error_separately(self) -> None:
        profiler = _profiler(self)

        class FailedRefreshVault:
            def recall_context(self, *_args, **_kwargs):
                return {"degraded": False, "stage_timings_ms": {}}

            def _ensure_fresh_retrieval_index(self):
                return False

        stages = {stage: [] for stage in profiler.STAGE_NAMES}
        stages["index_refresh"] = []
        degraded = []
        reasons = {}
        caches = {}
        sample_errors = {}
        scenario_errors = {}
        profiler._run_concurrent(
            FailedRefreshVault(),
            lambda: None,
            1,
            "fast",
            ["test query"],
            stages,
            degraded,
            reasons,
            caches,
            sample_errors,
            scenario_errors,
        )
        successful = len(degraded) - sum(sample_errors.values())
        passed, _ = profiler._acceptance(
            "fast",
            "fixture",
            stages,
            sample_count=len(degraded),
            requested_sample_count=1,
            successful_sample_count=successful,
            sample_error_count=sum(sample_errors.values()),
            scenario_error_count=sum(scenario_errors.values()),
        )

        self.assertEqual(sample_errors, {})
        self.assertEqual(scenario_errors, {"RuntimeError": 1})
        self.assertFalse(passed)

    def test_private_snapshot_filters_operational_and_secret_files(self) -> None:
        profiler = _profiler(self)
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source"
            source.mkdir(mode=0o700)
            (source / "wiki").mkdir()
            (source / "wiki" / "safe.md").write_text("ordinary corpus text\n")
            (source / ".env.local").write_text("PRIVATE_SECRET_SHOULD_NOT_COPY\n")
            (source / ".git").mkdir()
            (source / ".git" / "config").write_text("private git metadata\n")
            (source / "backups").mkdir()
            (source / "backups" / "backup.md").write_text("backup text\n")
            (source / ".second-brain-cache").mkdir()
            (source / ".second-brain-cache" / "metrics.jsonl").write_text("metrics\n")
            snapshot = Path(temporary) / "snapshot"
            profiler.safe_snapshot_copy(source, snapshot)
            self.assertEqual(
                sorted(path.relative_to(snapshot).as_posix() for path in snapshot.rglob("*")),
                [".profile-snapshot", "wiki", "wiki/safe.md"],
            )
            self.assertEqual(snapshot.stat().st_mode & 0o777, 0o700)
            self.assertEqual((snapshot / "wiki" / "safe.md").stat().st_mode & 0o777, 0o600)

    def test_warm_profile_reports_only_aggregate_stage_data(self) -> None:
        profiler = _profiler(self)
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source"
            (source / "wiki").mkdir(parents=True)
            (source / "wiki" / "safe.md").write_text("PROFILE_PAGE_SECRET\n")
            snapshot = Path(temporary) / "snapshot"
            profiler.safe_snapshot_copy(source, snapshot)
            with patch.object(
                profiler,
                "_profile_queries",
                return_value=["PROFILE_QUERY_SECRET"] * 2,
            ):
                report = profiler.profile_scenario(
                    snapshot,
                    mode="fast",
                    provider="fixture",
                    scenario="warm",
                    iterations=2,
                )
        self.assertEqual(report["scenario"], "warm")
        self.assertEqual(report["sample_count"], 2)
        self.assertIn("total", report["stage_distributions"])
        self.assertEqual(report["stage_distributions"]["total"]["sample_count"], 2)
        samples = report.get("sample_diagnostics")
        self.assertIsInstance(samples, list)
        self.assertEqual(len(samples or []), 2)
        for key in (
            "local_worker_ms",
            "pre_ranking_critical_path_ms",
            "elapsed_before_rerank_ms",
            "planned_timeout_ms",
            "limiting_budget",
            "candidate_count",
            "payload_bytes",
            "provider_calls",
            "rerank_attempts",
            "rerank_outcome",
            "cache_status",
            "semantic_row_count",
        ):
            self.assertIn(key, (samples or [{}])[0])
        self.assertNotIn("query", (samples or [{}])[0])
        self.assertNotIn("PROFILE_QUERY_SECRET", json.dumps(report))
        self.assertNotIn("PROFILE_PAGE_SECRET", json.dumps(report))
        self.assertNotIn("query", report)
        self.assertNotIn("source_text", report)

    def test_concurrent_readers_only_scan_after_the_fixture_write(self) -> None:
        profiler = _profiler(self)
        reader_started = threading.Event()
        write_finished = threading.Event()
        observed = []

        def slow_fixture_write():
            # Give any prematurely released reader a chance to see the old snapshot.
            reader_started.wait(timeout=0.1)
            write_finished.set()

        class FixtureVault:
            def recall_context(self, *_args, **_kwargs):
                observed.append(write_finished.is_set())
                reader_started.set()
                return {"degraded": False, "stage_timings_ms": {}}

            def _ensure_fresh_retrieval_index(self):
                return write_finished.is_set()

        stages = {key: [] for key in (*profiler.STAGE_NAMES, "index_refresh")}
        errors = {}
        profiler._run_concurrent(
            FixtureVault(), slow_fixture_write, 4, "fast", ["query"] * 4,
            stages, [], {}, {}, {}, errors,
        )
        self.assertEqual(errors, {})
        self.assertEqual(observed, [True] * 4)

    def test_concurrent_scenario_runs_one_stale_page_refresh(self) -> None:
        profiler = _profiler(self)
        refresh = Vault._refresh_changed_retrieval_pages
        refresh_calls = []

        def track_refresh(instance, *args, **kwargs):
            refresh_calls.append(1)
            return refresh(instance, *args, **kwargs)

        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source"
            (source / "wiki").mkdir(parents=True)
            (source / "wiki" / "safe.md").write_text("deployment settings\n")
            snapshot = Path(temporary) / "snapshot"
            profiler.safe_snapshot_copy(source, snapshot)
            with patch.object(Vault, "_refresh_changed_retrieval_pages", track_refresh):
                report = profiler.profile_scenario(
                    snapshot,
                    mode="fast",
                    provider="fixture",
                    scenario="concurrent",
                    iterations=4,
                )

        self.assertEqual(refresh_calls, [1])
        self.assertEqual(report["scenario_counts"]["reader_count"], 4)
        self.assertEqual(report["stage_distributions"]["index_refresh"]["sample_count"], 1)

    def test_profile_refuses_production_root(self) -> None:
        profiler = _profiler(self)
        with self.assertRaisesRegex(ValueError, "snapshot"):
            profiler.validate_snapshot_root(Path.home() / ".local/share/second-brain")


if __name__ == "__main__":
    unittest.main()
