from pathlib import Path
import tempfile
import unittest

from scripts.eval_postwrite_rerank import FixtureProvider
from second_brain_mcp.recall_generation import RequestRerankMemo
from second_brain_mcp.vault import Vault
from tests.second_brain_test_support import RerankingOpenAIClient


class PostwriteRerankTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.rows = [{"path": f"wiki/{n}.md", "title": n, "snippet": f"About {n}",
                      "score": score, "rank_signals": ["lexical"]}
                     for n, score in (("alpha", 3.), ("beta", 1.))]

    def memo(self, client):
        vault = Vault(self.root, openai_enabled=True, openai_client=client)
        result = vault._rerank_recall_results("backup", self.rows, 2, 3.5)
        self.assertEqual(result.rerank_status, "succeeded")
        memo = RequestRerankMemo()
        memo.remember(self.rows, result)
        return memo

    def test_reblends_current_scores_and_returns_current_evidence(self):
        memo = self.memo(FixtureProvider(lambda _: None))
        rows = [{**self.rows[0], "score": 0., "rank_signals": ["graph"], "status": "paused"},
                self.rows[1]]
        fresh = memo.lookup(rows)
        self.assertEqual([r["title"] for r in fresh], ["beta", "alpha"])
        self.assertAlmostEqual(fresh[0]["score"], .45 + .55 * .6)
        self.assertAlmostEqual(fresh[1]["score"], .55 * .6)
        self.assertEqual(fresh[1]["rank_signals"], ["graph", "reranker"])
        self.assertEqual(fresh[1]["status"], "paused")

    def test_miss_after_any_visible_provider_input_or_membership_change(self):
        memo = self.memo(FixtureProvider(lambda _: None))
        for change in ({"path": "wiki/c.md"}, {"title": "Revised"}, {"snippet": "Corrected"},
                       {"categories": ["technology"]}, {"tags": ["release-management"]}):
            with self.subTest(change=change):
                self.assertIsNone(memo.lookup([{**self.rows[0], **change}, self.rows[1]]))
        self.assertIsNone(memo.lookup(self.rows[::-1]))
        self.assertIsNone(memo.lookup(self.rows[:1]))

    def test_injected_provider_receiving_base_scores_requires_matching_scores(self):
        memo = self.memo(RerankingOpenAIClient({}))
        self.assertIsNone(memo.lookup([{**self.rows[0], "score": 9.}, self.rows[1]]))
