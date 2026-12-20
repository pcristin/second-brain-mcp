"""Taxonomy is searchable metadata, while snippets remain original evidence."""
import hashlib
import sqlite3
from unittest.mock import patch

from triage_test_support import GitVaultTestCase
from second_brain_mcp.retrieval import build_retrieval_chunk, chunk_fts_text


class TaxonomyRetrievalTests(GitVaultTestCase):
    def recipe(self, path='wiki/kebab.md', extra=''):
        return self.write(path, '---\ntitle: Шашлык на углях\ntype: idea\nstatus: active\n'
                          'categories_json: ["recipes"]\ntags_json: ["grilling", "kebab"]\n'
                          + extra + '---\n# Шашлык на углях\nЗамаринуй мясо в луке и обжарь на углях.\n')

    def recall(self, query, **kwargs):
        return self.vault.recall_context(query, limit=1, include_recent=False, **kwargs)

    def test_bilingual_category_beats_many_software_recipe_distractors(self):
        self.recipe()
        for index in range(80):
            self.write(f'wiki/software-{index:03}.md',
                       f'# Cool recipes for software {index}\nCool recipes configure a Python cache.\n')
        self.vault.rebuild_retrieval_index()
        for query in ('cool recipes', 'крутые рецепты', 'grilling'):
            with self.subTest(query=query):
                item = self.recall(query)['recommended_context'][0]
                self.assertEqual(item['path'], 'wiki/kebab.md')
                self.assertEqual(item['categories'], ['recipes'])
                self.assertIn('taxonomy', item['rank_signals'])
                self.assertNotIn('recipes', item['snippet'])

    def test_taxonomy_refresh_and_undo_preserve_chunk_identity(self):
        page = self.recipe()
        original = page.read_text()
        self.vault.rebuild_retrieval_index()
        initial = self.vault._wiki_retrieval_chunks()[0]
        with sqlite3.connect(self.vault._retrieval_db_path()) as conn:
            original_hash = conn.execute('SELECT embedding_hash FROM chunks WHERE path = ?', ('wiki/kebab.md',)).fetchone()[0]
            self.assertEqual(conn.execute('SELECT count(*) FROM chunk_fts WHERE chunk_fts MATCH ?', ('recipes',)).fetchone()[0], 1)
        self.assertEqual(self.recall('cool recipes')['recommended_context'][0]['path'], 'wiki/kebab.md')
        page.write_text(original.replace('["recipes"]', '["travel"]').replace('["grilling", "kebab"]', '[]'))
        changed = self.recall('cool recipes')
        self.assertEqual(changed['recommended_context'], [])
        with sqlite3.connect(self.vault._retrieval_db_path()) as conn:
            row = conn.execute('SELECT chunk_id, embedding_hash, text FROM chunks WHERE path = ?', ('wiki/kebab.md',)).fetchone()
            self.assertEqual(row[0], initial['chunk_id'])
            self.assertNotEqual(row[1], original_hash)
            self.assertEqual(row[2], initial['text'])
            self.assertEqual(conn.execute('SELECT count(*) FROM chunk_fts WHERE chunk_fts MATCH ?', ('recipes',)).fetchone()[0], 0)
        page.write_text(original)
        restored = self.recall('cool recipes')['recommended_context'][0]
        self.assertEqual(restored['path'], 'wiki/kebab.md')
        final = self.vault._wiki_retrieval_chunks()[0]
        self.assertEqual(initial['chunk_id'], final['chunk_id'])
        with sqlite3.connect(self.vault._retrieval_db_path()) as conn:
            self.assertEqual(conn.execute('SELECT embedding_hash FROM chunks WHERE path = ?', ('wiki/kebab.md',)).fetchone()[0], original_hash)

    def test_scope_trust_retraction_and_lifecycle_filter_before_category_limit(self):
        self.recipe('wiki/z-eligible.md', 'scope: cooking\n')
        for index in range(30):
            for label, extra in (
                ('wrong-scope', 'scope: software\n'),
                ('untrusted', 'scope: cooking\ntrust_zone: external\n'),
                ('retracted', 'scope: cooking\nretracted_at: 2026-01-01\n'),
                ('expired', 'scope: cooking\nvalid_until: 2020-01-01\n'),
            ):
                self.recipe(f'wiki/a-{label}-{index:02}.md', extra)
        self.vault.rebuild_retrieval_index()
        result = self.recall('cool recipes', scope='cooking')
        self.assertEqual(result['recommended_context'][0]['path'], 'wiki/z-eligible.md')

    def test_metadata_indexes_and_embeddings_include_taxonomy_without_changing_body(self):
        page = {'path': 'wiki/kebab.md', 'title': 'Шашлык', 'categories': ['recipes'], 'tags': ['grilling']}
        legacy = build_retrieval_chunk({k: v for k, v in page.items() if k not in ('categories', 'tags')}, 0, 'Шашлык', 'Мясо и лук')
        chunk = build_retrieval_chunk(page, 0, 'Шашлык', 'Мясо и лук')
        self.assertEqual(chunk['chunk_id'], legacy['chunk_id'])
        self.assertEqual(chunk['content_hash'], legacy['content_hash'])
        self.assertEqual(chunk['snippet'], legacy['snippet'])
        self.assertNotEqual(chunk['embedding_hash'], legacy['embedding_hash'])
        self.assertIn('recipes', chunk['embedding_text'])
        self.assertIn('recipes', chunk_fts_text(chunk))
        self.assertEqual(legacy['embedding_hash'], hashlib.sha256('Шашлык\nШашлык\nМясо и лук'.encode()).hexdigest())

    def test_page_metadata_returns_empty_taxonomy_for_legacy_notes(self):
        self.write('wiki/plain.md', '# Plain note\nOriginal body.\n')
        metadata = self.vault._page_metadata('wiki/plain.md')
        self.assertEqual(metadata['categories'], [])
        self.assertEqual(metadata['tags'], [])

    def test_indexed_category_candidates_filter_superseded_and_future_records(self):
        self.recipe('wiki/z-current.md', 'scope: cooking\n')
        for index in range(30):
            self.recipe(f'wiki/old-{index:02}.md',
                        'scope: cooking\nsuperseded_by: wiki/replacement.md\n')
            self.recipe(f'wiki/future-{index:02}.md',
                        'scope: cooking\nvalid_from: 2999-01-01\n')
        self.write('wiki/replacement.md', '---\ntitle: Replacement\nscope: cooking\n'
                   'valid_from: 2020-01-01\n---\n# Replacement\nNew cooking guidance.\n')
        self.vault.rebuild_retrieval_index()
        from second_brain_mcp.taxonomy_recall import TaxonomyRecallContext, TaxonomyRecallService
        from second_brain_mcp.recall_request import RecallRequest
        service = TaxonomyRecallService(TaxonomyRecallContext(
            self.vault._retrieval_db_path(), lambda: True, lambda conn: True))
        candidates = service.search(RecallRequest('cool recipes', limit=1, scope='cooking'))
        self.assertEqual([item['path'] for item in candidates], ['wiki/z-current.md'])
        historical = service.search(RecallRequest('cool recipes', limit=1, scope='cooking', as_of='2019-01-01'))
        self.assertIn('wiki/old-00.md', [item['path'] for item in historical])

    def test_indexed_subject_lookup_uses_no_markdown_scan_and_rejects_stale_index(self):
        self.recipe()
        self.vault.rebuild_retrieval_index()
        from second_brain_mcp.taxonomy_recall import TaxonomyRecallContext, TaxonomyRecallService
        from second_brain_mcp.recall_request import RecallRequest
        context = TaxonomyRecallContext(self.vault._retrieval_db_path(), lambda: True, lambda conn: True)
        with patch('pathlib.Path.rglob', side_effect=AssertionError('uncached vault scan')):
            result = TaxonomyRecallService(context).search(RecallRequest('cool recipes', limit=1))
        self.assertEqual(result[0]['path'], 'wiki/kebab.md')
        stale = TaxonomyRecallContext(context.database_path, lambda: True, lambda conn: False)
        self.assertEqual(TaxonomyRecallService(stale).search(RecallRequest('cool recipes')), [])

    def test_retraction_and_delete_remove_taxonomy_projection_incrementally(self):
        page = self.recipe()
        self.vault.rebuild_retrieval_index()
        self.assertTrue(self.recall('cool recipes')['recommended_context'])
        page.write_text(page.read_text().replace('status: active', 'status: active\nretracted_at: 2026-01-01'))
        self.assertEqual(self.recall('cool recipes')['recommended_context'], [])
        self.recipe()
        self.assertTrue(self.recall('cool recipes')['recommended_context'])
        page.unlink()
        self.assertEqual(self.recall('cool recipes')['recommended_context'], [])

    def test_reranker_receives_categories_and_tags_without_rewriting_snippet(self):
        import json
        from second_brain_mcp.embeddings import OpenAIHttpClient
        client = OpenAIHttpClient('fixture-key')
        candidate = {'path': 'wiki/kebab.md', 'title': 'Шашлык', 'snippet': 'Мясо и лук',
                     'categories': ['recipes'], 'tags': ['grilling'], 'score': .02}
        from second_brain_mcp.reranking_service import RerankingContext, RerankingService
        service = RerankingService(RerankingContext(
            provider_enabled=True, client=lambda: client, enabled=lambda: True,
            candidate_limit=lambda: 12, models=lambda: ['fixture-model'],
            schedule=lambda invoke, timeout_seconds, **kwargs: invoke(timeout_seconds)))
        response = {'choices': [{'message': {'content': '{"results": [{"path": "wiki/kebab.md", "score": 0.9}, {"path": "wiki/software.md", "score": 0.1}]}'}}]}
        distractor = {'path': 'wiki/software.md', 'title': 'Python recipe', 'snippet': 'Configure a cache.', 'score': .02}
        with patch.object(client, '_post_json', return_value=response) as post:
            result = service.maybe_rerank('cool recipes', [candidate, distractor], 2, timeout_seconds=1)
        self.assertEqual(result[0]['path'], 'wiki/kebab.md')
        payload = post.call_args.args[1]
        compact = json.loads(payload['messages'][1]['content'])['candidates'][0]
        self.assertEqual(compact['categories'], ['recipes'])
        self.assertEqual(compact['tags'], ['grilling'])
        self.assertEqual(compact['snippet'], 'Мясо и лук')

    def test_successor_forward_link_filters_old_category_before_candidate_limit(self):
        self.recipe('wiki/z-current.md', 'scope: cooking\n')
        for index in range(15):
            self.recipe(f'wiki/old-{index:02}.md', 'scope: cooking\n')
            self.write(f'wiki/replacement-{index:02}.md',
                       '---\ntitle: Updated guidance\nscope: cooking\nvalid_from: 2020-01-01\n'
                       f'supersedes: wiki/old-{index:02}.md\n---\n# Updated guidance\nCurrent guidance.\n')
        self.vault.rebuild_retrieval_index()
        from second_brain_mcp.taxonomy_recall import TaxonomyRecallContext, TaxonomyRecallService
        from second_brain_mcp.recall_request import RecallRequest
        context = TaxonomyRecallContext(self.vault._retrieval_db_path(), lambda: True, lambda conn: True)
        candidates = TaxonomyRecallService(context).search(RecallRequest('cool recipes', limit=1, scope='cooking'))
        self.assertEqual([item['path'] for item in candidates], ['wiki/z-current.md'])

    def test_generic_query_modifier_is_not_an_independent_subject_match(self):
        self.recipe()
        self.write('wiki/software.md', '---\ntitle: Cool software recipes\n'
                   'categories_json: ["technology"]\ntags_json: ["cool"]\n---\n'
                   '# Cool software recipes\nCool recipes configure software.\n')
        self.vault.rebuild_retrieval_index()
        from second_brain_mcp.taxonomy_recall import TaxonomyRecallContext, TaxonomyRecallService
        from second_brain_mcp.recall_request import RecallRequest
        context = TaxonomyRecallContext(self.vault._retrieval_db_path(), lambda: True, lambda conn: True)
        candidates = TaxonomyRecallService(context).search(RecallRequest('cool recipes', limit=1))
        self.assertEqual([item['path'] for item in candidates], ['wiki/kebab.md'])
        self.assertEqual(self.recall('cool recipes')['recommended_context'][0]['path'], 'wiki/kebab.md')

    def test_unchecked_recipe_is_discoverable_only_in_attributed_source_lane(self):
        self.recipe('wiki/sources/kebab.md', 'trust_zone: external\nprivacy: personal\n')
        for index in range(30):
            self.write(f'wiki/sources/software-{index:02}.md', '---\ntype: source\n'
                       'privacy: personal\ntrust_zone: external\n---\n'
                       '# Cool software recipes\nCool recipes configure software.\n')
        self.vault.rebuild_retrieval_index()
        result = self.recall('cool recipes')
        self.assertEqual(result['recommended_context'], [])
        item = result['attributed_source_context'][0]
        self.assertEqual(item['path'], 'wiki/sources/kebab.md')
        self.assertEqual(item['categories'], ['recipes'])
        self.assertEqual(item['trust_zone'], 'untrusted')
        self.assertFalse(item['verified'])
        self.assertFalse(item['eligible_for_verification'])
        self.assertIn('Замаринуй мясо', item['source_excerpt'])
        self.assertNotIn('recipes', item['source_excerpt'])
