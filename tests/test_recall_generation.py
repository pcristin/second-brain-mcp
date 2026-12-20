from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import second_brain_mcp.recall_service as recall_service
import second_brain_mcp.vault_recall as vault_recall
from second_brain_mcp.server import Vault
from second_brain_mcp.vault_recall_metadata import recall_candidate_metadata


PAGE = (
    "---\n"
    "title: Pinned Generation Policy\n"
    "type: decision\n"
    "status: active\n"
    "privacy: personal\n"
    "---\n\n"
    "The original policy marker is useful recall context.\n"
)


class RecallGenerationConsistencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "vault"
        page = self.root / "wiki" / "decisions" / "policy.md"
        page.parent.mkdir(parents=True)
        page.write_text(PAGE, encoding="utf-8")
        self.page = page
        self.rel_path = "wiki/decisions/policy.md"
        self.vault = Vault(self.root)
        self.vault.rebuild_retrieval_index()

    def mutate_canonical_generation(self) -> None:
        with self.vault._canonical_mutation_lock():
            self.page.write_text(
                PAGE.replace("original policy marker", "changed policy marker"),
                encoding="utf-8",
            )

    def recall_fast_without_provider(self) -> dict[str, object]:
        return self.vault.recall_context(
            "original policy marker",
            include_recent=False,
            mode="fast",
            include_semantic=False,
            include_derived_signals=False,
            refresh_index=False,
        )

    def assert_generation_change_response(self, result: dict[str, object]) -> None:
        self.assertEqual(result["recommended_context"], [])
        self.assertEqual(result["recent_context"], [])
        self.assertEqual(result["related_context"], [])
        self.assertTrue(result["degraded"])
        self.assertIn("source_generation_changed", result["missing_signals"])
        self.assertIn("source_generation_changed", result["degraded_reasons"])

    def test_gather_to_rank_generation_change_discards_pinned_signals(self) -> None:
        original_fast = recall_service._fast_semantic_results

        def mutate_after_gather(*args, **kwargs):
            self.mutate_canonical_generation()
            return original_fast(*args, **kwargs)

        with patch.object(recall_service, "_fast_semantic_results", new=mutate_after_gather):
            result = self.recall_fast_without_provider()

        self.assert_generation_change_response(result)

    def test_rank_to_return_generation_change_discards_pinned_signals(self) -> None:
        original_finalize = vault_recall.finalize_pinned_response

        def mutate_before_final_validation(*args, **kwargs):
            self.mutate_canonical_generation()
            return original_finalize(*args, **kwargs)

        with patch.object(
            vault_recall,
            "finalize_pinned_response",
            new=mutate_before_final_validation,
        ):
            result = self.recall_fast_without_provider()

        self.assert_generation_change_response(result)

    def test_late_change_invalidates_the_entire_recall_projection(self) -> None:
        from dataclasses import replace
        from second_brain_mcp.vault_recall import RecallService

        for boundary in ('after_verify', 'before_attributed_read'):
            with self.subTest(boundary=boundary):
                verified = False
                def verify(query, result, as_of):
                    nonlocal verified
                    verified = True
                    self.assertTrue(result['recommended_context'])
                    result['verification'] = {'sources': [{'path': self.rel_path, 'usable': True}]}
                    result['conflicts'] = [{'path': self.rel_path}]
                    if boundary == 'after_verify':
                        self.mutate_canonical_generation()
                    return result

                finalize = vault_recall.finalize_pinned_response
                def finish(*args):
                    result = finalize(*args)
                    if verified and boundary == 'before_attributed_read':
                        self.mutate_canonical_generation()
                    return result

                service = RecallService(replace(self.vault.recall.context, verify_result=verify))
                with patch.object(vault_recall, 'finalize_pinned_response', new=finish):
                    result = service.recall_context('policy marker', include_semantic=False)
                self.assert_generation_change_response(result)
                self.assertFalse(result.get('verification', {}).get('sources'))
                self.assertFalse(result.get('conflicts'))
                self.assertFalse(result.get('retrieval_selection', {}).get('selected_candidates'))
                self.assertFalse(result.get('temporal_warnings'))
                self.assertEqual(result['attributed_context'], [])
                self.assertEqual(result['attributed_source_context'], [])
                self.assertFalse(result['attributed_context_status']['discovery_complete'])
                self.assertFalse(result['attributed_source_status']['discovery_complete'])

    def test_fast_retry_requires_time_and_an_isolated_generation_failure(self) -> None:
        from second_brain_mcp.query_cache import QueryEmbeddingCache

        for case, deadline, expected_reads in (
            ('deadline', 0, 1), ('cache_error', 8, 1),
        ):
            with self.subTest(case=case):
                reads = 0
                def lookup(*args, **kwargs):
                    nonlocal reads
                    reads += 1
                    self.mutate_canonical_generation()
                    if case == 'cache_error':
                        raise RuntimeError('cache unavailable')
                    return None

                with patch.object(QueryEmbeddingCache, 'get', new=lookup):
                    result = self.vault.recall_context('policy marker', deadline_seconds=deadline)
                self.assertEqual(reads, expected_reads)
                self.assert_generation_change_response(result)
                self.assertEqual(result['attributed_source_context'], [])
                self.assertEqual(result['attributed_context'], [])
                self.assertNotIn('verification', result)
                if case == 'cache_error':
                    self.assertIn('query_cache_failure', result['degraded_reasons'])

    def test_metadata_fallback_reads_under_shared_source_lock(self) -> None:
        original_safe_path = Vault._safe_path

        def assert_lock_held(vault: Vault, rel_path: str) -> Path:
            self.assertGreater(vault._mutation_local.wiki_source_read_depth, 0)
            return original_safe_path(vault, rel_path)

        with patch.object(Vault, "_safe_path", new=assert_lock_held):
            metadata = recall_candidate_metadata(self.vault, self.rel_path)

        self.assertEqual(metadata["title"], "Pinned Generation Policy")


if __name__ == "__main__":
    unittest.main()
