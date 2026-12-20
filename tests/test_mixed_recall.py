"""Exact vector math and invalidation across both bounded generation attempts."""
from pathlib import Path
import random
import struct
import tempfile
import unittest
from unittest.mock import patch

from second_brain_mcp.retrieval import cosine_similarity
from second_brain_mcp.semantic_vectors import cosine_scores
from second_brain_mcp.vault import Vault
from tests.second_brain_test_support import RerankingOpenAIClient


class MixedRecallTests(unittest.TestCase):
    def test_batched_scores_agree_with_scalar_across_batch_boundaries(self):
        rng = random.Random(131)
        query = [rng.uniform(-1, 1) for _ in range(128)]
        vectors = [[rng.uniform(-1, 1) for _ in query] for _ in range(255)]
        vectors.extend([[0.] * 128, query, query, [-x for x in query]])
        blobs = [struct.pack("<128f", *v) for v in vectors]
        rows = [(None, None, None, None, b) for b in blobs]
        scores = list(cosine_scores(rows, query, 128))
        for score, blob in zip(scores, blobs, strict=True):
            self.assertAlmostEqual(score, cosine_similarity(query, list(struct.unpack("<128f", blob))), places=13)
        self.assertEqual(scores[256], scores[257])
        self.assertEqual(set(cosine_scores(rows, [0.] * 128, 128)), {0.0})
        with self.assertRaises(ValueError):
            list(cosine_scores([(None, None, None, None, b"")], query, 128))

    def test_repeated_changes_during_reranking_fail_closed_after_one_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'wiki').mkdir()
            for i in range(5):
                (root / 'wiki' / f'{i}.md').write_text(f'# Alpha {i}\nAlpha procedure.')
            provider = RerankingOpenAIClient({})
            vault = Vault(root, openai_enabled=True, openai_client=provider,
                          embedding_model='fixture', embedding_dimensions=3)
            vault.reindex_embeddings()
            rerank = provider.rerank_results
            def retract(query, candidates, model):
                with vault._canonical_mutation_lock():
                    page = root / candidates[0]['path']
                    page.write_text('---\nretracted_at: 2026-01-01\n---\n' + page.read_text())
                return rerank(query, candidates, model)
            with patch.object(provider, 'rerank_results', side_effect=retract):
                result = vault.recall_context('Alpha', mode='balanced', include_recent=False)
            self.assertEqual(len(provider.rerank_calls), 2)
            self.assertEqual(result['rerank_attempts'], 2)
            self.assertIn('source_generation_changed', result['degraded_reasons'])
            for group in ('recommended_context','recent_context','related_context','attributed_context'):
                self.assertEqual(result[group], [])
