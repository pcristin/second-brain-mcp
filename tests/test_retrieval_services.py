"""Standalone retrieval services preserve snapshot and ranking boundaries."""
from contextlib import contextmanager, nullcontext
from dataclasses import replace
import importlib
from pathlib import Path
import sqlite3
import tempfile
import unittest

from second_brain_mcp import recall_ranker, vault_recall
from second_brain_mcp.frontmatter import parse_frontmatter
from second_brain_mcp.recall_request import RecallRequest


class RetrievalServiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def service_type(self, module, name):
        value = getattr(module, name, None)
        self.assertIsNotNone(value, f'{name} must be usable without Vault inheritance')
        return value

    def test_ranking_service_follows_supersession_and_scope_without_vault(self):
        service = self.service_type(recall_ranker, 'RecallRankingService')
        from second_brain_mcp.recall_context import RecallRankingContext
        for name, extra in [('old', 'superseded_by: wiki/current.md\n'), ('current', '')]:
            path = self.root / f'wiki/{name}.md'
            path.parent.mkdir(exist_ok=True)
            path.write_text('---\ntitle: Atlas policy\ntype: decision\nstatus: active\n'
                            'scope: atlas\nvalid_from: 2026-01-01\n' + extra + '---\nAtlas policy evidence.\n')
        def metadata(path, *, text):
            values = parse_frontmatter(text)
            return dict(values, path=path, page_type=values['type'])
        context = RecallRankingContext(
            root=self.root,
            safe_path=lambda path: self.root / path, page_metadata=metadata,
            candidate_metadata=lambda path: metadata(path, text=(self.root/path).read_text()),
            empty_candidate=recall_ranker.empty_recall_candidate,
            historical_intent=lambda query: False, meta_intent=lambda query: False,
            is_meta=lambda item: False, search_terms=lambda query: query.lower().split(),
            lifecycle_rank=lambda score, signals, metadata, query: (score, signals),
            status_rank=lambda score, signals, metadata, query: (score, signals))
        signals = dict(allowed_types=set(), lexical=[dict(path='wiki/old.md', title='Atlas policy', score=1)],
                       entity=[], type=[], graph=[], recent=[], missing_signals=[])
        ranking = service(context)
        result = ranking.rank(RecallRequest(query='Atlas policy', scope='atlas', as_of='2026-10-19'), signals, [])
        self.assertEqual([i['path'] for i in result['recommended_context']], ['wiki/current.md'])
        other = ranking.rank(RecallRequest(query='Atlas policy', scope='elsewhere', as_of='2026-10-19'), signals, [])
        self.assertEqual(other['recommended_context'], [])

    def test_recall_service_clears_results_when_verification_changes_generation(self):
        service = self.service_type(vault_recall, 'RecallService')
        from second_brain_mcp.recall_context import RecallContext
        generation = 1
        @contextmanager
        def read_snapshot():
            yield generation
        item = dict(path='wiki/policy.md', title='Policy', score=1)
        def rank(*args):
            return dict(recommended_context=[item], related_context=[], recent_context=[],
                        _ranked_context=[item], _recent_paths=[], missing_signals=[])
        def verify(query, result, as_of):
            nonlocal generation
            generation += 1
            return result
        context = RecallContext(
            root=self.root, database_path=self.root/'retrieval.sqlite3',
            read_snapshot=read_snapshot, ensure_recovered=lambda: None,
            embedding_model='fixture', embedding_dimensions=3, provider='fixture', space_id='fixture',
            gather_local=lambda request: {}, semantic_results=lambda *a, **kw: [],
            embed_query=lambda *a: [], rank_signals=rank, rerank=lambda *a: [],
            verify_result=verify, rerank_candidate_cap=6, target_seconds=4.75, rerank_max_seconds=3.5)
        result = service(context).recall_context('policy', include_semantic=False)
        self.assertEqual(result['recommended_context'], [])
        self.assertIn('source_generation_changed', result['degraded_reasons'])

    def test_semantic_service_closes_its_connection_before_vector_scoring(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.recall_semantic'),
                             'Semantic retrieval needs an independent service')
        from second_brain_mcp.recall_semantic import SemanticRecallService, SemanticRecallContext
        database = self.root/'retrieval.sqlite3'
        with sqlite3.connect(database) as conn:
            conn.executescript('''
                CREATE TABLE documents(path TEXT, title TEXT, page_type TEXT, status TEXT);
                CREATE TABLE chunks(chunk_id TEXT, path TEXT, heading TEXT, text TEXT, ordinal INT, embedding_hash TEXT);
                CREATE TABLE chunk_embeddings(chunk_id TEXT, provider TEXT, space_id TEXT, model TEXT,
                  dimensions INT, content_hash TEXT, embedding_blob BLOB);
                INSERT INTO documents VALUES('wiki/a.md','Alpha','concept','active');
                INSERT INTO chunks VALUES('a','wiki/a.md','','Alpha',0,'hash');
                INSERT INTO chunk_embeddings VALUES('a','fixture','fixture','fixture',3,'hash',X'00');
            ''')
        from unittest.mock import patch
        connections = []
        connect = sqlite3.connect
        def track(*args, **kwargs):
            connection = connect(*args, **kwargs)
            connections.append(connection)
            return connection
        def similarity(*args, **kwargs):
            with self.assertRaises(sqlite3.ProgrammingError):
                connections[-1].execute('SELECT 1')
            return 1.
        context = SemanticRecallContext(
            database_path=database, ensure_fresh=lambda: True, ensure_schema=lambda conn: None,
            model='fixture', dimensions=3, provider='fixture', space_id='fixture',
            decode_embedding=lambda *a: [1., 0., 0.], embedding_norm=lambda values: 1.,
            similarity=similarity, rank_results=lambda rows, *a, **kw: list(rows))
        with patch('sqlite3.connect', side_effect=track):
            result = SemanticRecallService(context).search([1., 0., 0.], 5, query='Alpha')
        self.assertEqual([item['path'] for item in result], ['wiki/a.md'])

    def test_recall_query_cache_is_partitioned_by_embedding_lineage(self):
        service = self.service_type(vault_recall, 'RecallService')
        from second_brain_mcp.recall_context import RecallContext
        from second_brain_mcp.query_cache import QueryEmbeddingCache
        database = self.root / 'retrieval.sqlite3'
        cache = QueryEmbeddingCache(database)
        cache.put('policy', 'fixture', 3, [1., 0., 0.], provider='one', space_id='one')
        def rank(request, local, semantic):
            return dict(recommended_context=semantic, related_context=[], recent_context=[],
                        _ranked_context=semantic, _recent_paths=[], missing_signals=[])
        context = RecallContext(
            root=self.root, database_path=database, read_snapshot=lambda: nullcontext(1),
            ensure_recovered=lambda: None, embedding_model='fixture', embedding_dimensions=3,
            provider='one', space_id='one', gather_local=lambda request: {},
            semantic_results=lambda vector, *a, **kw: [dict(path='wiki/policy.md', score=vector[0])],
            embed_query=lambda *args: self.fail('Fast recall must not call a provider'),
            rank_signals=rank, rerank=lambda *a: [], verify_result=lambda q, r, a: r,
            rerank_candidate_cap=6, target_seconds=4.75, rerank_max_seconds=3.5)
        result = service(context).recall_context('policy')
        self.assertEqual(result['cache_status'], 'hit')
        self.assertEqual(result['recommended_context'][0]['score'], 1.)
        other = service(replace(context, space_id='two')).recall_context('policy')
        self.assertEqual(other['cache_status'], 'miss')
        self.assertEqual(other['recommended_context'], [])


if __name__ == '__main__':
    unittest.main()
