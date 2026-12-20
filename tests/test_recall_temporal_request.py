from __future__ import annotations

import unittest

from second_brain_mcp.recall_service import RecallPorts, RecallRequest, recall_context


class RecallTemporalRequestTests(unittest.TestCase):
    @staticmethod
    def ports(captured: list[RecallRequest]) -> RecallPorts:
        def rank(request, _local, _semantic):
            captured.append(request)
            return {
                "mode": request.mode,
                "query": request.query,
                "recommended_context": [],
                "recent_context": [],
                "related_context": [],
                "missing_signals": [],
                "_ranked_context": [],
                "_recent_paths": [],
            }

        return RecallPorts(
            embedding_model="local",
            embedding_dimensions=2,
            gather_local=lambda _request: {"missing_signals": []},
            cache_get=lambda *_args: None,
            cache_put=lambda *_args: None,
            embed_query=lambda *_args: [],
            semantic_results=lambda *_args: [],
            rank_signals=rank,
            rerank=lambda *_args: [],
        )

    def test_scope_and_utc_as_of_reach_ranking_in_both_modes(self) -> None:
        for mode in ("fast", "balanced"):
            with self.subTest(mode=mode):
                captured: list[RecallRequest] = []
                recall_context(
                    RecallRequest(
                        query="current gateway",
                        mode=mode,
                        include_semantic=False,
                        scope="atlas",
                        as_of="2026-10-01T01:30:00+01:30",
                    ),
                    self.ports(captured),
                )
                self.assertEqual(len(captured), 1)
                self.assertEqual(captured[0].scope, "atlas")
                self.assertEqual(captured[0].as_of, "2026-10-01T00:00:00Z")

    def test_invalid_temporal_parameters_are_rejected_before_recall(self) -> None:
        ports = self.ports([])
        with self.assertRaisesRegex(ValueError, "ISO"):
            recall_context(
                RecallRequest(query="gateway", include_semantic=False, as_of="tomorrow"),
                ports,
            )
        with self.assertRaisesRegex(ValueError, "exact string"):
            recall_context(
                RecallRequest(query="gateway", include_semantic=False, scope=" atlas "),
                ports,
            )


if __name__ == "__main__":
    unittest.main()
