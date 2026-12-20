"""Strict search constraints across backend limits and public tool calls."""
from triage_test_support import GitVaultTestCase
from second_brain_mcp.search_api import search_page
from second_brain_mcp.tool_executor import ToolExecutor


class SearchTaxonomyFiltersTests(GitVaultTestCase):
    def page(self, name, categories='["recipes"]', tags='["lamb", "oven"]', extra=''):
        return self.write(f'wiki/{name}.md', f'---\ntitle: needle {name}\ntype: concept\nprivacy: personal\ntrust_zone: canonical\ncategories_json: {categories}\ntags_json: {tags}\n{extra}---\n# needle\nneedle supporting information about dinner.\n')

    def test_pre_cap_and_stale_index_fallback(self):
        for i in range(55):
            self.page(f'a{i:02}', '["technology"]', '["beef"]')
        self.page('zmatch')
        self.vault.rebuild_retrieval_index()
        self.assertEqual([x['path'] for x in self.vault.search_wiki('needle', category='Рецепты', tags=['баранина', 'духовка'])], ['wiki/zmatch.md'])
        self.page('zznew')
        self.assertEqual(len(self.vault.search_wiki('needle', tags=['lamb', 'oven'])), 2)
        self.assertEqual(self.vault.search_wiki('needle', tags=['lamb', 'beef']), [])
        self.assertEqual(len(self.vault.search_wiki('needle', tags=['lamb', 'beef'], tag_match='or')), 50)

    def test_cursor_is_canonical_and_filter_bound(self):
        for i in range(3): self.page(f'match{i}')
        first = search_page(self.vault, 'search_wiki', query='needle', tags=['lamb', 'oven'], limit=1)
        second = search_page(self.vault, 'search_wiki', query='needle', tags=['духовка', 'баранина'], limit=1, cursor=first['next_cursor'])
        self.assertNotEqual(first['items'][0]['path'], second['items'][0]['path'])
        for changed in ({}, {'tags':['lamb']}, {'tags':['lamb','oven'], 'tag_match':'or'}):
            with self.assertRaises(ValueError):
                search_page(self.vault, 'search_wiki', query='needle', cursor=first['next_cursor'], **changed)

    def test_public_hybrid_recall_answer_and_invalid_constraints(self):
        self.page('match')
        self.page('other', '["technology"]', '["beef"]')
        executor = ToolExecutor(self.vault)
        for tool in ('search_wiki', 'search_sources', 'hybrid_search_wiki', 'recall_context', 'answer_context'):
            for invalid in ({'category':'unknown'}, {'tag_match':'AND'}, {'tags':['lamb']*17}):
                with self.subTest(tool=tool, invalid=invalid):
                    self.assertTrue(executor.execute(tool, {'query':'needle', **invalid}).is_error)
        hybrid = self.vault.hybrid_search_wiki('needle', tags=['lamb'])
        self.assertEqual([x['path'] for x in hybrid['results']], ['wiki/match.md'])
        recall = self.vault.recall_context('needle', tags=['lamb'], include_semantic=False)
        for lane in ('recommended_context','related_context','recent_context'):
            self.assertTrue(all(x['path']=='wiki/match.md' for x in recall[lane]), (lane, recall[lane]))
        answer = self.vault.answer_context('needle', tags=['lamb'])
        self.assertTrue(all(x['path']=='wiki/match.md' for x in answer['citations']))
        self.assertNotIn('wiki/other.md', answer['top_candidate_paths'])

    def test_temporal_successor_does_not_resurrect_filtered_old_page(self):
        self.page('old', extra='superseded_by: ["wiki/new.md"]\nvalid_from: 2025-01-01\n')
        self.page('new', '["technology"]', '["beef"]', extra='supersedes: ["wiki/old.md"]\nvalid_from: 2025-02-01\n')
        result = self.vault.recall_context('needle', tags=['lamb'], include_semantic=False)
        self.assertEqual(result['recommended_context'], [])

    def test_stored_source_context_filters_explicit_labels(self):
        for name, tag in (('match','lamb'),('other','beef')):
            self.write(f'wiki/sources/{name}.md', f'---\ntitle: needle {name}\ntype: source\nprivacy: personal\ntrust_zone: external\ncategories_json: ["recipes"]\ntags_json: ["{tag}"]\n---\nneedle source text.')
        result=self.vault.recall_context('needle', tags=['lamb'], include_semantic=False)
        self.assertEqual([i['path'] for i in result['attributed_source_context']], ['wiki/sources/match.md'])

    def test_forward_only_successor_also_invalidates_filtered_predecessor(self):
        self.page('old', extra='valid_from: 2025-01-01\n')
        self.page('new', '["technology"]', '["beef"]', extra='supersedes: ["wiki/old.md"]\nvalid_from: 2025-02-01\n')
        result=self.vault.recall_context('needle', tags=['lamb'], include_semantic=False)
        self.assertEqual(result['recommended_context'], [])
