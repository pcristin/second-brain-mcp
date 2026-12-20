from __future__ import annotations

import unittest

from second_brain_mcp.recall_policy import plan_rerank


class RecallPolicyTests(unittest.TestCase):
    def test_candidate_window_adapts_to_requested_limit_and_six_item_cap(self):
        cases = (
            (1, 10, 2),
            (2, 10, 4),
            (3, 10, 6),
            (10, 20, 6),
            (10, 4, 4),
        )

        for requested, available, expected in cases:
            with self.subTest(requested=requested, available=available):
                plan = plan_rerank(
                    requested_limit=requested,
                    available_candidates=available,
                    elapsed_seconds=0.5,
                    hard_remaining_seconds=7.5,
                )
                self.assertTrue(plan.should_rerank)
                self.assertEqual(plan.candidate_limit, expected)

    def test_timeout_is_bounded_by_stage_target_and_hard_deadline(self):
        stage = plan_rerank(
            requested_limit=3,
            available_candidates=10,
            elapsed_seconds=0.5,
            hard_remaining_seconds=7.5,
        )
        target = plan_rerank(
            requested_limit=3,
            available_candidates=10,
            elapsed_seconds=3.0,
            hard_remaining_seconds=5.0,
        )
        hard = plan_rerank(
            requested_limit=3,
            available_candidates=10,
            elapsed_seconds=0.5,
            hard_remaining_seconds=1.25,
        )

        self.assertEqual(stage.timeout_seconds, 3.5)
        self.assertEqual(target.timeout_seconds, 1.75)
        self.assertEqual(hard.timeout_seconds, 1.25)

    def test_timing_overrides_remain_effective(self):
        plan = plan_rerank(
            requested_limit=3,
            available_candidates=10,
            elapsed_seconds=0.25,
            hard_remaining_seconds=4.0,
            candidate_cap=4,
            target_seconds=2.0,
            stage_cap_seconds=1.0,
            minimum_budget_seconds=0.1,
        )

        self.assertEqual(plan.candidate_limit, 4)
        self.assertEqual(plan.timeout_seconds, 1.0)

    def test_budget_exhaustion_does_not_launch_reranker(self):
        plan = plan_rerank(
            requested_limit=3,
            available_candidates=10,
            elapsed_seconds=4.6,
            hard_remaining_seconds=3.4,
        )

        self.assertFalse(plan.should_rerank)
        self.assertEqual(plan.reason, "budget_exhausted")
        self.assertAlmostEqual(plan.timeout_seconds, 0.15)

    def test_short_remaining_budget_preserves_base_ranking_without_provider_call(self):
        from second_brain_mcp.recall_service import RecallRequest, recall_context
        from tests.recall_service_support import RecallFixture
        fixture = RecallFixture(cached_embedding=[1.0, 0.0, 0.0])
        result = recall_context(
            RecallRequest(query="alpha", mode="balanced"), fixture.ports(),
            deadline_seconds=1.1,
        )
        self.assertEqual(result["rerank_status"], "not_attempted")
        self.assertEqual(result["rerank_attempts"], 0)
        self.assertEqual(result["recommended_context"][0]["path"], "wiki/projects/item-00.md")
        self.assertEqual(fixture.rerank_calls, [])

    def test_fewer_than_two_candidates_disables_reranker(self):
        plan = plan_rerank(
            requested_limit=3,
            available_candidates=1,
            elapsed_seconds=0.1,
            hard_remaining_seconds=7.9,
        )

        self.assertFalse(plan.should_rerank)
        self.assertEqual(plan.reason, "insufficient_candidates")
        self.assertEqual(plan.candidate_limit, 1)
        self.assertEqual(plan.timeout_seconds, 0.0)


if __name__ == "__main__":
    unittest.main()
