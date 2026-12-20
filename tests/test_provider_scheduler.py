from __future__ import annotations

import queue
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from second_brain_mcp.provider_scheduler import (
    PROVIDER_CALL_SCHEDULER,
    ProviderBusyError,
    ProviderCallScheduler,
    ProviderDeadlineError,
)
from second_brain_mcp.recall_service import RecallRequest, recall_context
from second_brain_mcp.reranker import RerankedItems
from second_brain_mcp.server import Vault
from tests.test_recall_service import RecallFixture
from tests.second_brain_test_support import FakeOpenAIClient
import second_brain_mcp.vault_provider_adapter as provider_adapter_module


class ProviderSchedulerTests(unittest.TestCase):
    def test_four_provider_calls_bound_admission_and_fast_recall(self) -> None:
        scheduler = PROVIDER_CALL_SCHEDULER
        release = threading.Event()
        started: queue.Queue[None] = queue.Queue()
        active_lock = threading.Lock()
        active = 0
        max_active = 0

        def blocked_provider_call(remaining_seconds: float) -> float:
            nonlocal active, max_active
            with active_lock:
                active += 1
                max_active = max(max_active, active)
            started.put(None)
            try:
                if not release.wait(timeout=5):
                    raise TimeoutError("test provider gate was not released")
                return remaining_seconds
            finally:
                with active_lock:
                    active -= 1

        with patch.object(provider_adapter_module, "PROVIDER_CALL_SCHEDULER", scheduler):
            with ThreadPoolExecutor(max_workers=14) as executor:
                running = [
                    executor.submit(
                        scheduler.call,
                        blocked_provider_call,
                        timeout_seconds=5,
                    )
                    for _ in range(4)
                ]
                for _ in range(4):
                    started.get(timeout=3)

                extra = [
                    executor.submit(
                        scheduler.call,
                        lambda _remaining: self.fail("queued provider call started"),
                        timeout_seconds=1,
                    )
                    for _ in range(10)
                ]
                busy_count = 0
                for future in extra:
                    with self.assertRaises(ProviderBusyError):
                        future.result(timeout=2)
                    busy_count += 1

                fixture_client = FakeOpenAIClient()
                with tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary) / "vault"
                    page = root / "wiki" / "projects" / "local.md"
                    page.parent.mkdir(parents=True)
                    page.write_text("# Local project\nA local recall result.\n", encoding="utf-8")
                    vault = Vault(
                        root,
                        openai_enabled=True,
                        openai_client=fixture_client,
                        embedding_model="test-model",
                        embedding_dimensions=3,
                    )
                    result = vault.recall_context(
                        "local project",
                        mode="fast",
                        deadline_seconds=2,
                        refresh_index=False,
                    )

                self.assertEqual(result["mode_used"], "fast")
                self.assertEqual(fixture_client.embedding_calls, [])
                provider_calls = []

                def never_admitted(_query, candidates, _model, timeout_seconds=None):
                    provider_calls.append(timeout_seconds)
                    return [
                        {"path": item["path"], "score": 1.0}
                        for item in candidates
                    ]

                with patch.object(
                    provider_adapter_module,
                    "PROVIDER_CALL_SCHEDULER",
                    scheduler,
                ):
                    rerank_result = vault._call_reranker_with_fallback(
                        never_admitted,
                        "local project",
                        [{"path": "wiki/a.md"}, {"path": "wiki/b.md"}],
                        {"wiki/a.md", "wiki/b.md"},
                        timeout_seconds=1,
                    )
                self.assertEqual(rerank_result.failure_code, "provider_busy")
                self.assertEqual(provider_calls, [])

                balanced = vault.recall_context(
                    "local project",
                    mode="balanced",
                    deadline_seconds=2,
                    refresh_index=False,
                )
                self.assertIn("provider_busy", balanced["degraded_reasons"])
                self.assertEqual(busy_count, 10)
                self.assertEqual(max_active, 4)
                self.assertEqual(active, 4)

                release.set()
                remaining = [future.result(timeout=3) for future in running]
                self.assertEqual(len(remaining), 4)

        recovered = scheduler.call(lambda remaining: remaining, timeout_seconds=1)
        self.assertGreater(recovered, 0)

    def test_provider_busy_rerank_is_an_explicit_recall_degradation(self) -> None:
        fixture = RecallFixture(cached_embedding=[1.0, 0.0, 0.0])
        ports = replace(
            fixture.ports(),
            rerank=lambda _query, candidates, limit, _timeout: RerankedItems(
                candidates[:limit],
                status="degraded",
                failure_code="provider_busy",
                attempts=0,
            ),
        )

        result = recall_context(
            RecallRequest(query="local", mode="balanced", limit=3),
            ports,
            deadline_seconds=2,
        )

        self.assertIn("provider_busy", result["degraded_reasons"])
        self.assertEqual(result["rerank_failure_code"], "provider_busy")

    def test_embedding_adapter_passes_remaining_timeout_to_provider(self) -> None:
        scheduler = ProviderCallScheduler(max_in_flight=1, minimum_budget_seconds=0.01)

        class TimeoutClient:
            def __init__(self) -> None:
                self.timeouts = []

            def embed_text(self, _text, _model, _dimensions, timeout_seconds=None):
                self.timeouts.append(timeout_seconds)
                return [1.0, 0.0, 0.0]

        client = TimeoutClient()
        try:
            with tempfile.TemporaryDirectory() as temporary:
                vault = Vault(
                    Path(temporary) / "vault",
                    openai_enabled=True,
                    openai_client=client,
                    embedding_model="test-model",
                    embedding_dimensions=3,
                )
                with patch.object(provider_adapter_module, "PROVIDER_CALL_SCHEDULER", scheduler):
                    result = vault._embed_recall_query("query", timeout_seconds=1)

            self.assertEqual(result, [1.0, 0.0, 0.0])
            self.assertEqual(len(client.timeouts), 1)
            self.assertGreater(client.timeouts[0], 0)
            self.assertLessEqual(client.timeouts[0], 1)
        finally:
            scheduler.shutdown(wait=True)

    def test_reranker_adapter_passes_remaining_timeout_to_provider(self) -> None:
        scheduler = ProviderCallScheduler(max_in_flight=1, minimum_budget_seconds=0.01)
        received = []

        def rerank(_query, candidates, _model, timeout_seconds=None):
            received.append(timeout_seconds)
            return [
                {"path": candidate["path"], "score": 1.0}
                for candidate in candidates
            ]

        try:
            with tempfile.TemporaryDirectory() as temporary:
                vault = Vault(Path(temporary) / "vault", openai_enabled=True)
                with patch.object(provider_adapter_module, "PROVIDER_CALL_SCHEDULER", scheduler):
                    result = vault._call_reranker_with_fallback(
                        rerank,
                        "query",
                        [{"path": "wiki/a.md"}, {"path": "wiki/b.md"}],
                        {"wiki/a.md", "wiki/b.md"},
                        timeout_seconds=1,
                    )

            self.assertEqual(result.status, "succeeded", repr(result))
            self.assertEqual(len(received), 1)
            self.assertGreater(received[0], 0)
            self.assertLessEqual(received[0], 1)
        finally:
            scheduler.shutdown(wait=True)

    def test_timed_out_running_call_keeps_slot_until_provider_exits(self) -> None:
        scheduler = ProviderCallScheduler(
            max_in_flight=1,
            admission_timeout_seconds=0.01,
            minimum_budget_seconds=0.01,
        )
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()

        def blocked(_remaining_seconds: float) -> str:
            started.set()
            try:
                release.wait(timeout=3)
                return "finished"
            finally:
                finished.set()

        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                call = executor.submit(
                    scheduler.call,
                    blocked,
                    timeout_seconds=0.05,
                )
                self.assertTrue(started.wait(timeout=1))
                with self.assertRaises(ProviderDeadlineError):
                    call.result(timeout=1)
                with self.assertRaises(ProviderBusyError):
                    scheduler.call(lambda _remaining: "unexpected", timeout_seconds=0.5)

                release.set()
                self.assertTrue(finished.wait(timeout=1))
                self.assertEqual(
                    scheduler.call(lambda _remaining: "recovered", timeout_seconds=1),
                    "recovered",
                )
        finally:
            release.set()
            scheduler.shutdown(wait=True)

    def test_provider_failure_does_not_leak_capacity_and_receives_remaining_budget(self) -> None:
        scheduler = ProviderCallScheduler(max_in_flight=1, minimum_budget_seconds=0.01)
        received = []

        def failing(remaining_seconds: float) -> None:
            received.append(remaining_seconds)
            raise ValueError("provider failure")

        try:
            with self.assertRaisesRegex(ValueError, "provider failure"):
                scheduler.call(failing, timeout_seconds=1)
            self.assertEqual(len(received), 1)
            self.assertGreater(received[0], 0)
            self.assertLessEqual(received[0], 1)
            self.assertEqual(
                scheduler.call(lambda remaining: "recovered", timeout_seconds=1),
                "recovered",
            )
        finally:
            scheduler.shutdown(wait=True)


if __name__ == "__main__":
    unittest.main()
