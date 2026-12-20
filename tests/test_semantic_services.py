"""Standalone semantic/provider orchestration against disposable indexed files."""
import importlib.util
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch


class SemanticServiceTests(unittest.TestCase):
    def test_semantic_search_reindexes_missing_lineage_then_reuses_complete_index(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.semantic_search'))
        from second_brain_mcp.semantic_search import SemanticSearchService
        from second_brain_mcp.semantic_context import SemanticSearchContext
        from second_brain_mcp.retrieval import embedding_from_blob, vector_norm, cosine_similarity
        from tests.embedding_service_support import services
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'wiki').mkdir()
            (root/'wiki/a.md').write_text('# Alpha\nEvidence.')
            index, queue, batch, jobs = services(root, lambda *args: [1.0, 0.0])
            batch.reindex_all()
            rebuilds = []
            def rebuild():
                rebuilds.append(1)
                return batch.reindex_all()
            search = SemanticSearchService(SemanticSearchContext(
                database_path=index.context.database_path, ensure_recovered=lambda: None,
                model=queue.context.model, dimensions=queue.context.dimensions,
                lineage=queue.context.lineage, require_provider=lambda: None,
                ensure_schema=queue.context.ensure_schema, is_fresh=index.is_fresh,
                reindex=rebuild, client=lambda: object(), embed=lambda *a: [1.0, 0.0],
                norm=vector_norm, decode=embedding_from_blob, cosine=cosine_similarity,
                candidate_limit=lambda: 5, rank=lambda items, query, limit: list(items)[:limit],
                rerank=lambda query, items, limit: items[:limit]))
            connections = []
            class Tracked(sqlite3.Connection):
                closed = False
                def close(self):
                    self.closed = True
                    super().close()
            original_connect = sqlite3.connect
            def connect(*args, **kwargs):
                conn = original_connect(*args, **kwargs, factory=Tracked)
                connections.append(conn)
                return conn
            def embed(*args):
                self.assertTrue(connections)
                self.assertTrue(all(conn.closed for conn in connections))
                return [1.0, 0.0]
            def cosine(*args, **kwargs):
                self.assertTrue(all(conn.closed for conn in connections))
                return cosine_similarity(*args, **kwargs)
            search = replace(search, context=replace(search.context, embed=embed, cosine=cosine))
            with patch('second_brain_mcp.semantic_search.sqlite3.connect', side_effect=connect):
                result = search.search('Alpha')
            self.assertEqual(result[0]['path'], 'wiki/a.md')
            self.assertEqual(rebuilds, [])
            with sqlite3.connect(index.context.database_path) as conn:
                conn.execute("UPDATE chunk_embeddings SET space_id='old'")
            self.assertEqual(search.search('Alpha')[0]['path'], 'wiki/a.md')
            self.assertEqual(rebuilds, [1])

    def test_reranking_malformed_provider_result_preserves_candidates(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.reranking_service'))
        from second_brain_mcp.reranking_service import RerankingContext, RerankingService
        class Client:
            def rerank_results(self, *args, **kwargs):
                return []
        service = RerankingService(RerankingContext(
            provider_enabled=True, client=lambda: Client(), enabled=lambda: True,
            candidate_limit=lambda: 5, models=lambda: ['fixture'],
            schedule=lambda fn, **kw: fn(kw['timeout_seconds'])))
        items = [dict(path='wiki/a.md', score=1), dict(path='wiki/b.md', score=0.5)]
        result = service.maybe_rerank('query', items, 2, timeout_seconds=1)
        self.assertEqual([r['path'] for r in result], ['wiki/a.md', 'wiki/b.md'])
        self.assertNotEqual(result.rerank_status, 'succeeded')

    def test_facade_rerank_configuration_preserves_classmethod_hooks(self):
        from second_brain_mcp.vault import Vault
        class Custom(Vault):
            @staticmethod
            def _rerank_model(): return 'primary'
            @staticmethod
            def _rerank_fallback_model(): return 'secondary'
            @staticmethod
            def _bounded_recall_seconds(name, default): return 1.25
        self.assertEqual(Custom._rerank_models(), ['primary', 'secondary'])
        self.assertEqual(Custom._balanced_target_seconds(), 1.25)
        self.assertEqual(Custom._rerank_max_seconds(), 1.25)


if __name__ == '__main__':
    unittest.main()
