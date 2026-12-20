from __future__ import annotations

import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

from second_brain_mcp.query_cache import QueryEmbeddingCache
from second_brain_mcp.recall_service import RecallRequest, recall_context
from second_brain_mcp.reranker import RerankedItems
from second_brain_mcp.vault import Vault
from tests.recall_service_support import (
    RecallFixture,
    TEST_PROVIDER_SCHEDULER,
    rank_without_local_candidates,
)


class RecallServiceTests(unittest.TestCase):
    def _drain_local_recall_slots(self) -> None:
        from second_brain_mcp import recall_service

        slots = recall_service._LOCAL_RECALL_SLOTS
        acquired = 0
        try:
            for _ in range(recall_service._LOCAL_RECALL_WORKERS):
                self.assertTrue(slots.acquire(timeout=2))
                acquired += 1
        finally:
            for _ in range(acquired):
                slots.release()

    def test_fast_mode_never_embeds_or_reranks_on_cache_miss(self) -> None:
        fixture = RecallFixture()

        result = recall_context(
            RecallRequest(query="alpha", limit=3, mode="fast"),
            fixture.ports(),
        )

        self.assertEqual(result["mode_requested"], "fast")
        self.assertEqual(result["mode_used"], "fast")
        self.assertEqual(fixture.embed_calls, 0)
        self.assertEqual(fixture.rerank_calls, [])
        self.assertFalse(result["degraded"])
        self.assertEqual(result["cache_status"], "miss")
        self.assertEqual(result["rerank_status"], "skipped")

    def test_fast_mode_uses_cached_semantic_embedding_without_network(self) -> None:
        fixture = RecallFixture(cached_embedding=[1.0, 0.0, 0.0])

        result = recall_context(
            RecallRequest(query="alpha", limit=3, mode="fast"),
            fixture.ports(),
        )

        self.assertEqual(result["mode_used"], "fast")
        self.assertEqual(fixture.embed_calls, 0)
        self.assertEqual(fixture.semantic_calls, 1)
        self.assertEqual(result["cache_status"], "hit")
        self.assertIn("semantic", result["recommended_context"][0]["rank_signals"])

    def test_balanced_embedding_timeout_returns_local_result_within_deadline(self) -> None:
        fixture = RecallFixture(embed_delay=0.20)
        started = time.monotonic()

        result = recall_context(
            RecallRequest(query="alpha", limit=3, mode="balanced"),
            fixture.ports(),
            deadline_seconds=0.03,
        )

        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.15)
        self.assertEqual(result["mode_used"], "fast")
        self.assertTrue(result["degraded"])
        self.assertIn("embedding_timeout", result["degraded_reasons"])
        self.assertEqual(result["cache_status"], "timeout")
        self.assertLess(result["stage_timings_ms"]["total"], 150)

    def test_balanced_requests_do_not_spawn_per_request_worker_pools(self) -> None:
        self._drain_local_recall_slots()
        fixture = RecallFixture(cached_embedding=[1.0, 0.0, 0.0])
        callers = 8
        local_capacity = 4
        all_gathering = threading.Event()
        release_gathering = threading.Event()
        overflow_finished = threading.Event()
        count_lock = threading.Lock()
        gathering_count = 0
        overflow_count = 0

        def blocked_gather(request: RecallRequest) -> dict[str, Any]:
            nonlocal gathering_count
            with count_lock:
                gathering_count += 1
                if gathering_count == local_capacity:
                    all_gathering.set()
            if not release_gathering.wait(timeout=2):
                raise TimeoutError("test gather release timed out")
            return fixture.gather_local(request)

        ports = replace(
            fixture.ports(),
            gather_local=blocked_gather,
            rank_signals=rank_without_local_candidates,
        )
        baseline_threads = {
            thread.ident for thread in threading.enumerate()
        }
        results: list[dict[str, Any]] = []
        thread_errors: list[Exception] = []
        result_lock = threading.Lock()

        def run_recall() -> None:
            nonlocal overflow_count
            try:
                result = recall_context(
                    RecallRequest(query="alpha", mode="balanced"),
                    ports,
                    deadline_seconds=2.0,
                )
            except Exception as exc:
                with result_lock:
                    thread_errors.append(exc)
                return
            with result_lock:
                results.append(result)
                if "local_recall_busy" in result["degraded_reasons"]:
                    overflow_count += 1
                    if overflow_count == callers - local_capacity:
                        overflow_finished.set()

        threads = [
            threading.Thread(
                target=run_recall,
                name=f"recall-test-caller-{index}",
            )
            for index in range(callers)
        ]
        for thread in threads:
            thread.start()
        try:
            self.assertTrue(all_gathering.wait(timeout=1))
            self.assertTrue(overflow_finished.wait(timeout=1))
            caller_names = {
                thread.name for thread in threads
            }
            spawned_workers = [
                thread
                for thread in threading.enumerate()
                if thread.ident not in baseline_threads
                and thread.name not in caller_names
            ]
            self.assertLessEqual(
                len(spawned_workers),
                4,
                "balanced requests created per-request worker pools",
            )
        finally:
            release_gathering.set()
            for thread in threads:
                thread.join(timeout=2)

        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(len(results), callers)
        self.assertEqual(thread_errors, [])
        self.assertEqual(gathering_count, local_capacity)
        self.assertEqual(overflow_count, callers - local_capacity)

    def test_balanced_local_pool_saturation_fails_fast_with_degradation(self) -> None:
        self._drain_local_recall_slots()
        fixture = RecallFixture(cached_embedding=[1.0, 0.0, 0.0])
        callers = 4
        all_gathering = threading.Event()
        release_gathering = threading.Event()
        count_lock = threading.Lock()
        gathering_count = 0

        def blocked_gather(request: RecallRequest) -> dict[str, Any]:
            nonlocal gathering_count
            with count_lock:
                gathering_count += 1
                if gathering_count == callers:
                    all_gathering.set()
            if not release_gathering.wait(timeout=3):
                raise TimeoutError("test gather release timed out")
            return fixture.gather_local(request)

        ports = replace(
            fixture.ports(),
            gather_local=blocked_gather,
            rank_signals=rank_without_local_candidates,
        )
        holding_threads = [
            threading.Thread(
                target=lambda: run_holder()
            )
            for _ in range(callers)
        ]

        holder_errors: list[Exception] = []

        def run_holder() -> None:
            try:
                recall_context(
                    RecallRequest(query="alpha", mode="balanced"),
                    ports,
                    deadline_seconds=2.0,
                )
            except Exception as exc:
                holder_errors.append(exc)

        for thread in holding_threads:
            thread.start()
        overflow_finished = threading.Event()
        overflow_results: list[dict[str, Any]] = []
        overflow_errors: list[Exception] = []

        def run_overflow() -> None:
            try:
                overflow_results.append(
                    recall_context(
                        RecallRequest(query="alpha", mode="balanced"),
                        ports,
                        deadline_seconds=0.5,
                    )
                )
            except Exception as exc:
                overflow_errors.append(exc)
            finally:
                overflow_finished.set()

        overflow_thread = threading.Thread(target=run_overflow)
        try:
            self.assertTrue(all_gathering.wait(timeout=1))
            overflow_thread.start()
            completed_while_saturated = overflow_finished.wait(timeout=0.35)
        finally:
            release_gathering.set()
            for thread in holding_threads:
                thread.join(timeout=2)
            if overflow_thread.ident is not None:
                overflow_thread.join(timeout=2)

        self.assertTrue(completed_while_saturated)
        self.assertEqual(gathering_count, callers)
        self.assertEqual(holder_errors, [])
        self.assertEqual(len(overflow_results), 1)
        self.assertEqual(overflow_errors, [])
        self.assertTrue(overflow_results[0]["degraded"])
        self.assertIn("local_recall_busy", overflow_results[0]["degraded_reasons"])

    def test_balanced_local_gather_respects_request_deadline(self) -> None:
        fixture = RecallFixture(local_delay=0.20)
        started = time.monotonic()

        with self.assertRaisesRegex(
            TimeoutError,
            "local recall gathering exceeded its deadline",
        ):
            recall_context(
                RecallRequest(query="alpha", mode="balanced"),
                fixture.ports(),
                deadline_seconds=0.03,
            )

        self.assertLess(time.monotonic() - started, 0.15)

    def test_balanced_mode_populates_cache_and_bounds_reranker_to_six(self) -> None:
        fixture = RecallFixture(candidate_count=20)

        result = recall_context(
            RecallRequest(query="alpha", limit=5, mode="balanced"),
            fixture.ports(),
            deadline_seconds=2.0,
        )

        self.assertEqual(result["mode_used"], "balanced")
        self.assertEqual(fixture.embed_calls, 1)
        self.assertEqual(fixture.cache_puts, 1)
        self.assertEqual(len(fixture.rerank_calls), 1)
        self.assertEqual(len(fixture.rerank_calls[0]), 6)
        self.assertEqual(result["cache_status"], "miss")
        self.assertEqual(result["rerank_status"], "succeeded")
        self.assertLess(result["stage_timings_ms"]["total"], 1000)

    def test_balanced_rerank_times_out_at_target_budget_before_hard_deadline(self):
        fixture = RecallFixture(candidate_count=10, rerank_delay=0.20)
        started = time.monotonic()

        result = recall_context(
            RecallRequest(query="alpha", limit=3, mode="balanced"),
            fixture.ports(),
            deadline_seconds=2.0,
            target_latency_seconds=0.05,
            rerank_max_seconds=0.5,
            rerank_minimum_seconds=0.01,
        )

        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.15)
        self.assertEqual(result["rerank_status"], "timeout")
        self.assertEqual(result["rerank_failure_code"], "deadline_exhausted")
        self.assertIn("rerank_timeout", result["degraded_reasons"])
        self.assertLessEqual(fixture.rerank_timeouts[0], 0.05)

    def test_balanced_does_not_launch_reranker_after_target_budget_exhausted(self):
        fixture = RecallFixture(candidate_count=10, local_delay=0.06)

        result = recall_context(
            RecallRequest(query="alpha", limit=3, mode="balanced"),
            fixture.ports(),
            deadline_seconds=2.0,
            target_latency_seconds=0.05,
            rerank_max_seconds=0.5,
            rerank_minimum_seconds=0.01,
        )

        self.assertEqual(fixture.rerank_calls, [])
        self.assertEqual(result["rerank_status"], "not_attempted")
        self.assertEqual(result["rerank_failure_code"], "deadline_exhausted")
        self.assertIn("rerank_budget_exhausted", result["degraded_reasons"])

    def test_invalid_mode_is_rejected_before_work(self) -> None:
        fixture = RecallFixture()

        with self.assertRaisesRegex(ValueError, "invalid recall mode"):
            recall_context(
                RecallRequest(query="alpha", mode="slow"),
                fixture.ports(),
            )

        self.assertEqual(fixture.embed_calls, 0)

    def test_malformed_reranker_degrades_to_local_ranking(self) -> None:
        fixture = RecallFixture(rerank_error=ValueError("malformed"))

        result = recall_context(
            RecallRequest(query="alpha", mode="balanced"),
            fixture.ports(),
            deadline_seconds=2.0,
        )

        self.assertTrue(result["degraded"])
        self.assertIn("rerank_failure", result["degraded_reasons"])
        self.assertEqual(result["rerank_status"], "degraded")
        self.assertEqual(
            result["recommended_context"][0]["path"],
            "wiki/projects/item-00.md",
        )

    def test_reranker_failure_code_is_exposed_without_private_error_text(self):
        fixture = RecallFixture()
        ports = replace(
            fixture.ports(),
            rerank=lambda _query, candidates, _limit, _timeout: RerankedItems(
                candidates,
                status="degraded",
                failure_code="invalid_schema",
                attempts=2,
            ),
        )

        result = recall_context(
            RecallRequest(query="alpha", mode="balanced"),
            ports,
            deadline_seconds=2.0,
        )

        self.assertEqual(result["rerank_status"], "degraded")
        self.assertEqual(result["rerank_failure_code"], "invalid_schema")
        self.assertEqual(result["rerank_attempts"], 2)
        self.assertIn("rerank_invalid_schema", result["degraded_reasons"])

    def test_inner_deadline_exhaustion_is_normalized_to_timeout_contract(self):
        fixture = RecallFixture(candidate_count=8)
        ports = replace(
            fixture.ports(),
            rerank=lambda _query, candidates, _limit, _timeout: RerankedItems(
                candidates,
                status="degraded",
                failure_code="deadline_exhausted",
                attempts=2,
            ),
        )

        result = recall_context(
            RecallRequest(query="alpha", mode="balanced"),
            ports,
            deadline_seconds=2.0,
        )

        self.assertEqual(result["rerank_status"], "timeout")
        self.assertEqual(result["rerank_failure_code"], "deadline_exhausted")
        self.assertEqual(result["rerank_attempts"], 2)
        self.assertIn("rerank_timeout", result["degraded_reasons"])
        self.assertNotIn(
            "rerank_deadline_exhausted",
            result["degraded_reasons"],
        )

    def test_merged_rerank_window_and_tail_have_monotonic_public_scores(self):
        fixture = RecallFixture(candidate_count=10)
        ports = replace(
            fixture.ports(),
            rerank=lambda _query, candidates, _limit, _timeout: [
                {
                    **item,
                    "score": 0.01 + (index * 0.01),
                }
                for index, item in enumerate(reversed(candidates))
            ],
        )

        result = recall_context(
            RecallRequest(query="alpha", limit=10, mode="balanced"),
            ports,
            deadline_seconds=2.0,
        )

        scores = [
            float(item["score"])
            for item in result["recommended_context"]
        ]
        self.assertEqual(len(scores), 10)
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_vault_fast_mode_uses_cache_but_never_calls_openai(self) -> None:
        class CountingOpenAI:
            def __init__(self) -> None:
                self.embed_calls = 0
                self.rerank_calls = 0

            def embed_text(
                self,
                text: str,
                _model: str,
                dimensions: int,
            ) -> list[float]:
                self.embed_calls += 1
                first = 1.0 if "alpha" in text.casefold() else 0.0
                return [first, *([0.0] * (dimensions - 1))]

            def rerank_results(
                self,
                _query: str,
                candidates: list[dict[str, Any]],
                _model: str,
            ) -> list[dict[str, Any]]:
                self.rerank_calls += 1
                return [
                    {"path": candidate["path"], "score": 1.0}
                    for candidate in candidates
                ]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            page = root / "wiki" / "projects" / "alpha.md"
            page.parent.mkdir(parents=True)
            page.write_text("# Alpha\n\nAlpha project context.\n", encoding="utf-8")
            client = CountingOpenAI()
            vault = Vault(
                root,
                openai_enabled=True,
                openai_client=client,
                embedding_dimensions=3,
            )
            vault.reindex_embeddings()
            lineage = vault._embedding_lineage()
            QueryEmbeddingCache(vault._retrieval_db_path()).put(
                "alpha",
                vault._embedding_model(),
                vault._embedding_dimensions(),
                [1.0, 0.0, 0.0],
                provider=lineage.provider,
                space_id=lineage.space_id,
            )
            client.embed_calls = 0

            result = vault.recall_context("alpha", mode="fast")

        self.assertEqual(client.embed_calls, 0)
        self.assertEqual(client.rerank_calls, 0)
        self.assertEqual(result["mode_used"], "fast")
        self.assertIn(
            "semantic",
            result["recommended_context"][0]["rank_signals"],
        )


if __name__ == "__main__":
    unittest.main()
