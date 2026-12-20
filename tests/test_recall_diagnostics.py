from __future__ import annotations

import time
import unittest
from dataclasses import replace
import json
from concurrent.futures import ThreadPoolExecutor
import threading
from unittest.mock import patch

from second_brain_mcp.embeddings import OpenAIHttpClient
from second_brain_mcp.provider_scheduler import ProviderCallScheduler, ProviderBusyError
from second_brain_mcp.recall_diagnostics import capture_recall_diagnostics
from second_brain_mcp.recall_policy import plan_rerank
from second_brain_mcp.recall_service import RecallRequest, recall_context
from second_brain_mcp.reranker import RerankedItems
from scripts.recall_profile_diagnostics import sample_diagnostics
from tests.recall_service_support import RecallFixture, rank_without_local_candidates


class RecallDiagnosticsTests(unittest.TestCase):
    def test_capture_snapshot_is_a_boolean_in_the_private_tool_audit(self):
        from pathlib import Path
        import tempfile
        from second_brain_mcp.recall_diagnostics import record_recall_diagnostic
        from second_brain_mcp.security_audit import AUDIT_REL
        from second_brain_mcp.tool_executor import ToolExecutor
        from second_brain_mcp.vault import Vault

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            executor = ToolExecutor(Vault(root))
            with capture_recall_diagnostics():
                record_recall_diagnostic("capture_overlap_snapshot", query="private example")
                executor._metric_best_effort("recall_context", ok=True, duration_ms=5)
            rows = (root / AUDIT_REL).read_text().splitlines()
            self.assertIs(json.loads(rows[-1]).get("capture_overlap_snapshot"), True)
            self.assertNotIn("private example", rows[-1])

    def test_local_workers_preserve_separate_caller_traces(self):
        from second_brain_mcp.recall_local import submit_timed_local_recall
        from second_brain_mcp.recall_diagnostics import record_recall_diagnostic

        barrier = threading.Barrier(2)

        def gather(step):
            barrier.wait(timeout=5)
            record_recall_diagnostic("local_step", step=step, duration_ms=1)
            return {"step": step}

        with capture_recall_diagnostics() as first:
            first_future = submit_timed_local_recall(gather, "lexical")
        with capture_recall_diagnostics() as second:
            second_future = submit_timed_local_recall(gather, "freshness")
        self.assertEqual(first_future.result(timeout=5)[0], {"step": "lexical"})
        self.assertEqual(second_future.result(timeout=5)[0], {"step": "freshness"})
        self.assertEqual([event["step"] for event in first.snapshot()], ["lexical"])
        self.assertEqual([event["step"] for event in second.snapshot()], ["freshness"])

    def test_local_profile_identifies_steps_without_recording_query_or_content(self):
        from pathlib import Path
        import tempfile
        from second_brain_mcp.vault import Vault
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "wiki").mkdir()
            (root / "wiki" / "alpha.md").write_text(
                "---\ntitle: Alpha\ntype: concept\nstatus: active\n---\nPRIVATE_CONTENT_MARKER alpha")
            vault = Vault(root)
            vault.rebuild_retrieval_index()
            with capture_recall_diagnostics() as trace:
                result = vault.recall_context("PRIVATE_QUERY_MARKER alpha")
            summary = sample_diagnostics(result, trace.snapshot())
            steps = summary.get("local_steps_ms", {})
            self.assertTrue({"source_lock", "freshness", "lexical", "entity", "type", "graph", "recent", "embedding_count"} <= steps.keys())
            self.assertTrue(all(value >= 0 for value in steps.values()))
            self.assertNotIn("PRIVATE_QUERY_MARKER", repr(summary))
            self.assertNotIn("PRIVATE_CONTENT_MARKER", repr(summary))

    def test_balanced_profile_summary_correlates_budget_calls_and_bytes_safely(self) -> None:
        scheduler = ProviderCallScheduler(max_in_flight=1, minimum_budget_seconds=0.001)
        client = OpenAIHttpClient("unit-test-key")
        fixture = RecallFixture(
            cached_embedding=[1.0, 0.0, 0.0],
            local_delay=0.01,
            candidate_count=4,
        )

        def semantic(_embedding, _limit):
            return [{
                "path": "wiki/private.md",
                "title": "PRIVATE_TITLE_MARKER",
                "snippet": "PRIVATE_PASSAGE_MARKER",
                "score": 0.99,
                "rank_signals": ["semantic"],
            }]

        def fake_post_json(_url, payload, timeout_seconds=None):
            time.sleep(0.02)
            request = json.loads(payload["messages"][1]["content"])
            return {"choices": [{"message": {"content": json.dumps({
                item["id"]: 0.8 for item in request["candidates"]
            })}}]}

        def rerank(query, candidates, _limit, timeout_seconds):
            rows = scheduler.call(
                lambda remaining: client.rerank_results(
                    query,
                    candidates,
                    "fixture-model",
                    timeout_seconds=remaining,
                ),
                timeout_seconds=timeout_seconds,
                diagnostic_kind="rerank",
            )
            return RerankedItems(rows, status="succeeded", attempts=1)

        ports = replace(fixture.ports(), semantic_results=semantic, rerank=rerank)
        try:
            with patch.object(client, "_post_json", side_effect=fake_post_json):
                with capture_recall_diagnostics() as trace:
                    result = recall_context(
                        RecallRequest(
                            query="PRIVATE_QUERY_MARKER",
                            mode="balanced",
                            limit=5,
                        ),
                        ports,
                        deadline_seconds=2,
                    )
            summary = sample_diagnostics(result, trace.snapshot())

            self.assertGreater(summary["local_worker_ms"], 0)
            self.assertGreater(summary["pre_ranking_critical_path_ms"], 0)
            self.assertGreater(summary["elapsed_before_rerank_ms"], 0)
            self.assertGreater(summary["planned_timeout_ms"], 0)
            self.assertIn(
                summary["limiting_budget"],
                {"hard_deadline", "stage_cap", "target_latency"},
            )
            self.assertGreater(summary["candidate_count"], 0)
            self.assertGreater(summary.get("payload_bytes") or 0, 0)
            self.assertEqual(summary["provider_calls"][0]["kind"], "rerank")
            self.assertEqual(summary["provider_calls"][0]["outcome"], "success")
            self.assertGreaterEqual(summary["provider_calls"][0]["operation_wait_ms"], 10)
            self.assertEqual(summary["rerank_attempts"], 1)
            self.assertEqual(summary["cache_status"], "hit")
            self.assertEqual(summary["semantic_row_count"], 1)
            serialized = json.dumps(summary)
            for marker in (
                "PRIVATE_QUERY_MARKER",
                "PRIVATE_TITLE_MARKER",
                "PRIVATE_PASSAGE_MARKER",
            ):
                self.assertNotIn(marker, serialized)
        finally:
            scheduler.shutdown(wait=True)

    def test_scheduler_diagnostics_separate_admission_from_provider_wait(self) -> None:
        scheduler = ProviderCallScheduler(
            max_in_flight=1,
            admission_timeout_seconds=0.02,
            minimum_budget_seconds=0.001,
        )
        started = threading.Event()
        release = threading.Event()

        def hold_slot(_budget: float) -> None:
            started.set()
            release.wait(timeout=2)

        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                holder = executor.submit(scheduler.call, hold_slot, timeout_seconds=1)
                self.assertTrue(started.wait(timeout=1))
                with capture_recall_diagnostics() as trace:
                    with self.assertRaises(ProviderBusyError):
                        scheduler.call(lambda _budget: None, timeout_seconds=0.1)
                release.set()
                holder.result(timeout=1)

            events = trace.snapshot()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].get("event"), "provider_call")
            self.assertGreaterEqual(events[0].get("admission_wait_ms", 0), 10)
            self.assertEqual(events[0].get("operation_wait_ms"), 0)
            self.assertEqual(events[0].get("outcome"), "provider_busy")
        finally:
            release.set()
            scheduler.shutdown(wait=True)

    def test_rerank_payload_diagnostic_keeps_only_serialized_byte_count(self) -> None:
        client = OpenAIHttpClient("unit-test-key")
        response = {
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "1": 0.9
                    })
                }
            }]
        }
        with patch.object(client, "_post_json", return_value=response):
            with capture_recall_diagnostics() as trace:
                client.rerank_results(
                    "PRIVATE_QUERY_MARKER",
                    [{
                        "path": "wiki/private.md",
                        "title": "PRIVATE_TITLE_MARKER",
                        "snippet": "PRIVATE_PASSAGE_MARKER",
                    }],
                    "fixture-model",
                )

        events = trace.snapshot()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].get("event"), "rerank_payload")
        self.assertGreater(events[0].get("payload_bytes", 0), 0)
        self.assertNotIn("PRIVATE_QUERY_MARKER", repr(events))
        self.assertNotIn("PRIVATE_PASSAGE_MARKER", repr(events))

    def test_rerank_plan_names_the_budget_that_limits_timeout(self) -> None:
        stage_limited = plan_rerank(
            requested_limit=5,
            available_candidates=10,
            elapsed_seconds=1.0,
            hard_remaining_seconds=7.0,
        )
        target_limited = plan_rerank(
            requested_limit=5,
            available_candidates=10,
            elapsed_seconds=2.0,
            hard_remaining_seconds=6.0,
        )

        self.assertEqual(getattr(stage_limited, "limiting_budget", None), "stage_cap")
        self.assertEqual(getattr(target_limited, "limiting_budget", None), "target_latency")

    def test_balanced_local_stage_measures_worker_not_semantic_wait(self) -> None:
        fixture = RecallFixture(cached_embedding=[1.0, 0.0, 0.0])

        def slow_semantic(embedding, limit):
            time.sleep(0.12)
            return fixture.semantic_results(embedding, limit)

        ports = replace(
            fixture.ports(),
            semantic_results=slow_semantic,
            rank_signals=rank_without_local_candidates,
        )
        result = recall_context(
            RecallRequest(query="alpha", mode="balanced"),
            ports,
            deadline_seconds=2,
        )

        self.assertGreaterEqual(result["stage_timings_ms"]["semantic"], 100)
        self.assertLess(result["stage_timings_ms"]["local"], 80)


if __name__ == "__main__":
    unittest.main()
