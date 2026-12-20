from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from second_brain_mcp.reranker import RerankedItems
from second_brain_mcp.vault import Vault


class RerankConfigurationTests(unittest.TestCase):
    def test_defaults_keep_model_order_and_use_compact_latency_policy(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                Vault._rerank_models(),
                ["gpt-5.4-mini", "gpt-5.4-nano"],
            )
            self.assertEqual(Vault._rerank_candidate_limit(), 6)
            self.assertEqual(Vault._balanced_target_seconds(), 4.75)
            self.assertEqual(Vault._rerank_max_seconds(), 3.5)

    def test_valid_timing_and_candidate_overrides_are_used(self):
        with mock.patch.dict(
            os.environ,
            {
                "SECOND_BRAIN_RERANK_LIMIT": "4",
                "SECOND_BRAIN_BALANCED_TARGET_SECONDS": "4.25",
                "SECOND_BRAIN_RERANK_MAX_SECONDS": "2.75",
            },
            clear=True,
        ):
            self.assertEqual(Vault._rerank_candidate_limit(), 4)
            self.assertEqual(Vault._balanced_target_seconds(), 4.25)
            self.assertEqual(Vault._rerank_max_seconds(), 2.75)

    def test_invalid_or_out_of_range_timing_values_are_bounded(self):
        cases = (
            ("invalid", "invalid", 4.75, 3.5),
            ("0", "0", 0.25, 0.25),
            ("99", "99", 8.0, 8.0),
        )
        for target, stage, expected_target, expected_stage in cases:
            with self.subTest(target=target, stage=stage):
                with mock.patch.dict(
                    os.environ,
                    {
                        "SECOND_BRAIN_BALANCED_TARGET_SECONDS": target,
                        "SECOND_BRAIN_RERANK_MAX_SECONDS": stage,
                    },
                    clear=True,
                ):
                    self.assertEqual(
                        Vault._balanced_target_seconds(),
                        expected_target,
                    )
                    self.assertEqual(
                        Vault._rerank_max_seconds(),
                        expected_stage,
                    )

    def test_vault_routes_bounded_policy_into_coordinator(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "wiki").mkdir()
            vault = Vault(root, openai_enabled=False)
            with mock.patch.dict(os.environ, {}, clear=True):
                with mock.patch(
                    "second_brain_mcp.vault_recall.coordinate_recall_context",
                    return_value={"ok": True},
                ) as coordinate:
                    result = vault.recall_context("alpha", mode="balanced")

        self.assertTrue(result["ok"])
        self.assertEqual(result["attributed_context"], [])
        self.assertFalse(result["attributed_context_status"]["discovery_complete"])
        request, ports = coordinate.call_args.args
        self.assertEqual(request.mode, "balanced")
        self.assertEqual(ports.rerank_candidate_cap, 6)
        self.assertEqual(
            coordinate.call_args.kwargs["target_latency_seconds"],
            4.75,
        )
        self.assertEqual(
            coordinate.call_args.kwargs["rerank_max_seconds"],
            3.5,
        )

    def test_disabled_reranker_reports_disabled_instead_of_succeeded(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "wiki").mkdir()
            vault = Vault(root, openai_enabled=False)
            candidates = [
                {"path": "wiki/a.md", "score": 1.0},
                {"path": "wiki/b.md", "score": 0.5},
            ]

            result = vault._rerank_recall_results(
                "alpha",
                candidates,
                limit=2,
                timeout_seconds=1.0,
            )

        self.assertIsInstance(result, RerankedItems)
        self.assertEqual(result.rerank_status, "disabled")
        self.assertEqual(result.rerank_failure_code, "")
        self.assertEqual(result.rerank_attempts, 0)


if __name__ == "__main__":
    unittest.main()
