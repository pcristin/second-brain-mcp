"""Offline contract tests. No weights, native extensions or API access required."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
from unittest import TestCase
from unittest.mock import Mock, patch

from second_brain_mcp import local_reranker as local
from second_brain_mcp.provider_scheduler import ProviderBusyError, ProviderDeadlineError
from second_brain_mcp.vault import Vault


class LocalRerankTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict("os.environ", {local.SETTING: str(self.root), "SECOND_BRAIN_RERANK_ENABLED": "1",
                                        local.DISAGREEMENT: "0"})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(local.load.cache_clear)
        self.client = Mock()
        self.vault = Vault(self.root, openai_enabled=True, openai_client=self.client)
        self.items = [dict(path="a", title="A", snippet="s" * 600, score=.5),
                      dict(path="b", title="B", snippet="t", score=.4)]

    def run_rank(self):
        return self.vault._rerank_recall_results("question", self.items, 2, 3.0)

    def test_local_scores_use_same_bounded_projection_and_replay(self):
        predictor = Mock(return_value=[-8, 8])
        with patch.object(local, "load", return_value=predictor):
            ranked = self.run_rank()
        self.assertEqual(ranked.rerank_status, "succeeded")
        self.assertEqual(ranked[0]["path"], "b")
        self.assertEqual(ranked.rerank_attempts, 1)
        self.assertEqual(predictor.call_args.args[0], "question")
        self.assertEqual(len(predictor.call_args.args[1][0]["snippet"]), 420)
        self.assertEqual(ranked.replay.apply(self.items), ranked)
        self.assertIsNone(ranked.replay.apply([{**self.items[0], "title": "Edited"}, self.items[1]]))
        self.client.rerank_results.assert_not_called()

    def test_missing_or_corrupt_weights_cannot_start_inference(self):
        for content in (None, b"not the model"):
            if content:
                (self.root / "model.onnx").write_bytes(content)
            local.load.cache_clear()
            result = self.run_rank()
            self.assertEqual(result, self.items)
            self.assertEqual(result.rerank_failure_code, "local_unavailable")
            self.assertEqual(local.status()["ready"], False)
            self.assertNotIn(str(self.root), str(local.status()))
        self.client.rerank_results.assert_not_called()

    def test_invalid_model_output_preserves_pre_rerank_order(self):
        for invalid in ([0], [1, float("nan")], [-10, float("inf")], [4, 3, 2]):
            with patch.object(local, "load", return_value=lambda *a: invalid):
                result = self.run_rank()
                self.assertEqual(result, self.items)
                self.assertEqual(result.rerank_failure_code, "local_unavailable")

    def test_health_reports_a_failed_local_backend_without_exposing_file_paths(self):
        self.vault.rebuild_retrieval_index()
        self.run_rank()
        result = self.vault.health_status()
        self.assertIn("local_reranker_unavailable", result["attention"]["actionable_reasons"])
        self.assertFalse(result["reranker"]["available"])
        self.assertFalse(result["ok"])
        self.assertNotIn(str(self.root), str(result["reranker"]))

    def test_busy_and_timeout_do_not_duplicate_work_or_send_snippets(self):
        for error, code in ((ProviderBusyError(), "provider_busy"), (ProviderDeadlineError(), "deadline_exhausted")):
            with patch.object(local.WORKER, "call", side_effect=error):
                result = self.run_rank()
                self.assertEqual(result.rerank_failure_code, code)
                self.assertEqual(result, self.items)
        self.client.rerank_results.assert_not_called()

    def test_agents_can_wait_for_one_inference_within_their_own_deadline(self):
        entered, release = threading.Event(), threading.Event()

        def predict(*args):
            entered.set()
            if not release.wait(2):
                raise AssertionError("worker was never released")
            return [-8, 8]

        with patch.object(local, "load", return_value=predict), ThreadPoolExecutor(1) as pool:
            first = pool.submit(self.run_rank)
            self.assertTrue(entered.wait(1))
            short = self.vault._rerank_recall_results("q", self.items, 2, .12)
            self.assertEqual(short.rerank_failure_code, "provider_busy")
            timer = threading.Timer(.22, release.set)
            timer.start()
            try:
                second = self.run_rank()
            finally:
                release.set()
                timer.cancel()
            self.assertEqual(first.result().rerank_status, "succeeded")
            self.assertEqual(second.rerank_status, "succeeded")
        self.client.rerank_results.assert_not_called()

    def test_opt_out_respected_and_no_effect_on_other_modes(self):
        with patch.dict("os.environ", {"SECOND_BRAIN_RERANK_ENABLED": "0"}), patch.object(local, "load") as load:
            self.assertEqual(self.run_rank().rerank_status, "disabled")
            load.assert_not_called()
        self.client.rerank_results.assert_not_called()

    def test_unconfigured_uses_previous_backend(self):
        with patch.dict("os.environ", {local.SETTING: ""}):
            self.client.rerank_results.return_value = [dict(path="a", score=1), dict(path="b", score=0)]
            self.assertEqual(self.run_rank().rerank_status, "succeeded")
            self.client.rerank_results.assert_called_once()

    def test_remote_second_opinion_requires_disagreement_and_remaining_budget(self):
        self.client.rerank_results.return_value = [dict(path="a", score=1), dict(path="b", score=0)]
        with patch.dict("os.environ", {local.DISAGREEMENT: "1"}):
            with patch.object(local, "load", return_value=lambda *a: [6, -4]):
                self.assertEqual(self.run_rank().route, "local")
                self.client.rerank_results.assert_not_called()
            with patch.object(local, "load", return_value=lambda *a: [-4, 6]):
                small = self.vault._rerank_recall_results("q", self.items, 2, .5)
                self.assertEqual(small.route, "local")
                self.client.rerank_results.assert_not_called()
                ranked = self.run_rank()
            self.assertEqual(ranked.route, "local_then_provider")
            self.assertEqual(ranked[0]["path"], "a")
            self.assertEqual(ranked.rerank_attempts, 2)
            self.assertEqual(ranked.replay.apply(self.items).route, ranked.route)
            self.client.rerank_results.assert_called_once()

    def test_agreement_uses_raw_winner_even_when_blending_masks_disagreement(self):
        self.client.rerank_results.return_value = [dict(path="a", score=0), dict(path="b", score=1)]
        with patch.dict("os.environ", {local.DISAGREEMENT: "1"}), \
                patch.object(local, "load", return_value=lambda *a: [0.1, 0.3]):
            result = self.run_rank()
        self.assertEqual(result[0]["path"], "b")
        self.assertIsNone(result.replay.apply(list(reversed(self.items))))

    def test_provider_error_keeps_local_result_with_visible_degradation(self):
        self.client.rerank_results.side_effect = RuntimeError("private error")
        with patch.dict("os.environ", {local.DISAGREEMENT: "1"}), \
                patch.object(local, "load", return_value=lambda *a: [-6, 6]):
            result = self.run_rank()
        self.assertEqual(result[0]["path"], "b")
        self.assertEqual(result.rerank_status, "degraded")
        self.assertEqual(result.rerank_failure_code, "api_error")
        self.assertNotIn("private error", str(result))
        self.assertIsNone(result.replay)
