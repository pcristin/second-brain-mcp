"""Regressions for vector scoring and semantic scan query norms."""

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class VectorSimilarityOptimizationTests(VaultTestCase):
    def _indexed_vault(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text(
            "# Alpha\nAlpha note.\n",
            encoding="utf-8",
        )
        (root / "wiki" / "concepts" / "beta.md").write_text(
            "# Beta\nBeta note.\n",
            encoding="utf-8",
        )
        vault = Vault(root, openai_enabled=True, openai_client=FakeOpenAIClient())
        vault.reindex_embeddings()
        return Vault, vault

    def test_balanced_semantic_scan_computes_query_norm_once_and_preserves_ranking(self):
        from unittest.mock import patch

        Vault, vault = self._indexed_vault()
        with patch.object(
            Vault,
            "_embedding_norm",
            wraps=Vault._embedding_norm,
        ) as query_norm:
            results = vault.semantic_search_wiki("alpha")

        self.assertEqual(query_norm.call_count, 1)
        self.assertEqual(results[0]["path"], "wiki/concepts/alpha.md")
        self.assertGreater(results[0]["score"], results[1]["score"])

    def test_fast_semantic_scan_computes_query_norm_once_and_preserves_ranking(self):
        from unittest.mock import patch

        Vault, vault = self._indexed_vault()
        query_embedding = [1.0] + [0.0] * (vault._embedding_dimensions() - 1)

        with patch.object(
            Vault,
            "_embedding_norm",
            wraps=Vault._embedding_norm,
        ) as query_norm:
            results = vault._semantic_results_for_embedding(
                query_embedding,
                10,
                query="alpha",
            )

        self.assertEqual(query_norm.call_count, 1)
        self.assertEqual(results[0]["path"], "wiki/concepts/alpha.md")
        self.assertGreater(results[0]["score"], results[1]["score"])
