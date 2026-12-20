"""Controlled labels reject incidental tokens and retain independent subjects."""
import unittest

from second_brain_mcp.memory_taxonomy import (
    taxonomy_metadata, taxonomy_match, taxonomy_questions, tag_candidates,
)


class CatalogTests(unittest.TestCase):
    def test_unknown_status_dates_and_identity_are_not_active_tags(self):
        self.assertEqual(taxonomy_metadata({'tags': ['approved', '2026-11-07', 'private-customer', 'lamb']}),
                         {'categories': [], 'tags': ['lamb']})

    def test_phrase_aliases_are_bilingual_and_preserve_concepts(self):
        for phrase in ('due diligence', 'комплексная проверка'):
            self.assertGreater(taxonomy_match(phrase, {'tags': ['due-diligence']}), 0)
        self.assertEqual(taxonomy_metadata({'tags': ['baking', 'духовка']} )['tags'], ['baking', 'oven'])
        self.assertIn('due-diligence', tag_candidates('Analysis', 'Проведена комплексная проверка.', {}))
        self.assertNotIn('due-diligence', tag_candidates('', 'undue diligencex', {}))

    def test_all_categories_independently_assessed_with_bounded_tags(self):
        questions = taxonomy_questions('Research', 'Financial risk analysis and analyst QA workflow', {}, limit=18)
        expected = {'recipes', 'technology', 'travel', 'food', 'health', 'finance', 'work', 'learning',
                    'entertainment', 'home', 'personal', 'ideas'}
        self.assertEqual({q.removeprefix('category_') for q in questions if q.startswith('category_')}, expected)
        self.assertNotIn('topic', questions)
        self.assertLessEqual(len(questions), 18)
        self.assertTrue(all(q['criteria'].keys() == {'yes', 'no', 'unclear'} for q in questions.values()))

    def test_catalog_integrity_and_proposals(self):
        from second_brain_mcp.taxonomy_catalog import catalog_snapshot, proposed_tags, normalize_tag
        catalog = catalog_snapshot()
        self.assertEqual(len(catalog['categories']), 12)
        self.assertGreaterEqual(len(catalog['tags']), 100)
        self.assertLessEqual(len(catalog['tags']), 250)
        ids = set()
        aliases = {}
        for entry in catalog['categories'] + catalog['tags']:
            self.assertNotIn(entry['id'], ids)
            ids.add(entry['id'])
            self.assertTrue(entry['name_en'] and entry['name_ru'] and entry['definition'])
            self.assertTrue(set(entry['categories']) <= {e['id'] for e in catalog['categories']})
            for alias in entry['aliases'] + [entry['id']]:
                from second_brain_mcp.taxonomy_catalog import normalize_phrase
                key = normalize_phrase(alias)
                self.assertIn(aliases.get(key, entry['id']), (entry['id'],))
                aliases[key] = entry['id']
        self.assertEqual(normalize_tag('комплексная проверка'), 'due-diligence')
        proposals = proposed_tags('NovelWidget', 'NovelWidget research', {'tags': ['approved', 'private-client', '2026-11-07']})
        self.assertIn('private-client', proposals)
        self.assertNotIn('approved', proposals)
        self.assertNotIn('2026-11-07', proposals)
        self.assertNotIn('research', proposals)
        self.assertLessEqual(len(proposals), 16)

    def test_shortlist_prioritizes_title_subject_and_keeps_unknowns_out(self):
        tags = tag_candidates('Lamb', 'API automation backups bots caching certificates code review concurrency Docker SQLite', {})
        self.assertIn('lamb', tags)
        self.assertLessEqual(len(tags), 8)
        self.assertNotIn('unregistered', tag_candidates('unregistered', 'unregistered', {}))

    def test_unclear_other_subject_does_not_erase_a_supported_subject(self):
        from second_brain_mcp.memory_taxonomy import aggregate_answer
        values = [{'choice':'yes','confidence':.9,'probabilities':{'yes':.9,'no':.05,'unclear':.05}},
                  {'choice':'unclear','confidence':.9,'probabilities':{'yes':.05,'no':.05,'unclear':.9}}]
        self.assertEqual(aggregate_answer('category_finance', values)['choice'], 'yes')

    def test_general_workflow_subjects_normalize_without_asserting_states_or_code_scope(self):
        from second_brain_mcp.taxonomy_catalog import normalize_tag
        expected = {'review': 'review-process', 'reviews': 'review-process', 're-review': 'review-process',
            'code review': 'code-review', 'verification': 'verification', 'claim verification': 'claim-verification',
            'validation': 'validation', 'handoff': 'handoffs', 'publication': 'publishing',
            'implementation': 'implementation', 'release': 'release-management', 'releases': 'release-management',
            'rollout': 'release-management', 'audit': 'auditing', 'eval': 'evaluation', 'evaluator': 'evaluation',
            'cleanup': 'data-cleanup', 'triage': 'issue-triage', 'diagnostic': 'diagnostics', 'diagnosis': 'diagnostics',
            'spec': 'requirements-specification', 'specification': 'requirements-specification',
            'recovery': 'failure-recovery', 'fallback': 'failure-recovery', 'maintenance': 'software-maintenance',
            'schema': 'data-modeling', 'integration': 'integration', 'metrics': 'metrics', 'queue': 'queues',
            'retention': 'data-retention', 'auth': 'authentication', 'capture': 'knowledge-capture',
            'test': 'testing', 'recall': 'retrieval', 'процесс рецензирования': 'review-process'}
        for token, canonical in expected.items():
            with self.subTest(token=token): self.assertEqual(normalize_tag(token), canonical)
        for token in ('approved', 'merged', 'verified', 'deployed', 'frozen', '2026-11-07', 'a4d51b876eaebc15', 'private-customer'):
            with self.subTest(token=token): self.assertIsNone(normalize_tag(token))
        self.assertGreater(taxonomy_match('процесс рецензирования', {'tags': ['review']}), 0)
        self.assertEqual(taxonomy_match('review', {'tags': ['code-review']}), 0)
