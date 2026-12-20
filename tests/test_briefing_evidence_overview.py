"""User-visible evidence remains useful without implying verified current truth."""
import hashlib
from unittest.mock import patch

from tests.test_project_briefing import write_page, structured_claim_page
from tests.second_brain_test_support import VaultTestCase
from second_brain_mcp.vault import Vault


class BriefingEvidenceOverviewTests(VaultTestCase):
    def make_project(self):
        _temp, root = self.make_root()
        write_page(root, 'wiki/projects/atlas.md', title='Atlas', page_type='project',
                   scope='atlas', body='# Atlas\n')
        return root

    def assert_bound(self, root, result):
        citations = {c['id']: c for c in result['citations']}
        for item in result['evidence_overview']['items']:
            self.assertEqual(item['verification_state'], 'unchecked')
            self.assertEqual(len(item['citation_ids']), 1)
            citation = citations[item['citation_ids'][0]]
            raw = (root / citation['path']).read_bytes()
            self.assertEqual(citation['content_sha256'], hashlib.sha256(raw).hexdigest())
            lines = raw.decode().splitlines(keepends=True)
            excerpt = ''.join(lines[citation['line_start'] - 1:citation['line_end']])
            self.assertEqual(citation['excerpt'], excerpt)
            self.assertEqual(item['text'], excerpt.rstrip('\r\n'))

    def test_large_project_keeps_bounded_evidence_when_current_truth_is_withheld(self):
        root = self.make_project()
        for i in range(177):
            structured_claim_page(root, f'wiki/decisions/item-{i:03}.md', title=f'Atlas item {i}',
                                  scope='atlas', subject=f'Atlas component {i}', relation='uses',
                                  value=f'configuration {i}', valid_from='2026-09-01')
        with patch('second_brain_mcp.read_verification.enabled', return_value=True):
            result = Vault(root).project_briefing('atlas', as_of='2026-10-01', limit=5)
        self.assertEqual(result['current_decisions'], [])
        overview = result.get('evidence_overview', {})
        self.assertEqual(overview.get('status'), 'unverified')
        self.assertEqual(overview['reason'], 'counterevidence_incomplete')
        self.assertEqual(overview['source_count'], 178)
        self.assertEqual(len(overview['items']), 5)
        self.assertTrue(overview['truncated'])
        self.assert_bound(root, result)

    def test_multilingual_correction_is_visible_and_superseded_plan_stays_historical(self):
        root = self.make_project()
        write_page(root, 'wiki/old.md', title='План запуска', page_type='decision', scope='atlas',
                   extra='valid_from: 2026-09-01', body='Запуск запланирован после проверки.\n')
        write_page(root, 'wiki/correction.md', title='Исправление состояния', page_type='log', scope='atlas',
                   extra='valid_from: 2026-09-12\nsupersedes: wiki/old.md',
                   body='Запуск отменён. Данные не публиковались.\n')
        write_page(root, 'wiki/task.md', title='Следующий шаг', page_type='task', scope='atlas',
                   extra='created: 2026-09-13', body='- [ ] Проверить возможность нового запуска.\n')
        result = Vault(root).project_briefing('atlas', as_of='2026-10-01', limit=5)
        overview = result.get('evidence_overview', {})
        self.assertEqual(overview.get('status'), 'unverified')
        by_path = {item['path']: item for item in overview['items']}
        self.assertIn('Запуск отменён', by_path['wiki/correction.md']['text'])
        self.assertEqual(by_path['wiki/correction.md']['kind'], 'historical_record')
        self.assertEqual(by_path['wiki/old.md']['temporal_state'], 'past')
        self.assertEqual(by_path['wiki/task.md']['kind'], 'recorded_action')
        self.assertEqual(by_path['wiki/task.md']['temporal_state'], 'undated')
        self.assert_bound(root, result)
        earlier = Vault(root).project_briefing('atlas', as_of='2026-09-02')
        earlier_paths = {item['path'] for item in earlier['evidence_overview']['items']}
        self.assertNotIn('wiki/correction.md', earlier_paths)
        self.assertNotIn('wiki/task.md', earlier_paths)

    def test_private_untrusted_and_unrelated_records_do_not_enter_overview(self):
        root = self.make_project()
        for name, extra, scope in [('private', 'privacy: sensitive', 'atlas'),
                                   ('external', 'trust_zone: external', 'atlas'),
                                   ('unrelated', '', 'elsewhere')]:
            write_page(root, f'wiki/{name}.md', title=name, page_type='log', scope=scope,
                       extra=extra, body=f'{name} content must not leak.\n')
        write_page(root, 'wiki/action.md', title='Work to inspect', page_type='task', scope='atlas',
                   body='- [ ] Inspect service readiness.\n')
        result = Vault(root).project_briefing('atlas')
        overview = result.get('evidence_overview', {})
        self.assertEqual(overview.get('status'), 'unverified')
        self.assertEqual([item['path'] for item in overview['items']], ['wiki/action.md'])

    def test_source_changed_during_verification_withholds_overview(self):
        root = self.make_project()
        write_page(root, 'wiki/action.md', title='Work to inspect', page_type='log', scope='atlas',
                   body='Service readiness was inspected.\n')
        def change_source(vault, result, *args, **kwargs):
            (root / 'wiki/action.md').write_text('Replaced during the read.\n')
            return result
        with patch('second_brain_mcp.read_verification.enabled', return_value=True), patch(
            'second_brain_mcp.read_verification_views.verified_briefing', side_effect=change_source
        ):
            result = Vault(root).project_briefing('atlas')
        overview = result.get('evidence_overview', {})
        self.assertEqual(overview.get('status'), 'unavailable')
        self.assertEqual(overview['items'], [])
        self.assertEqual(overview['reason'], 'source_changed')
        self.assertEqual(result['citations'], [])

    def test_generation_change_withholds_even_unchanged_excerpt(self):
        root = self.make_project()
        write_page(root, 'wiki/record.md', title='Inspection', page_type='log', scope='atlas',
                   body='Inspection was completed.\n')
        def change_generation(context, result, *args, **kwargs):
            from second_brain_mcp.mutation_coordinator import MutationCoordinator
            MutationCoordinator(context.root).increment_generation()
            return result
        with patch('second_brain_mcp.read_verification.enabled', return_value=True), patch(
            'second_brain_mcp.read_verification_views.verified_briefing', side_effect=change_generation
        ):
            result = Vault(root).project_briefing('atlas')
        self.assertEqual(result['evidence_overview']['items'], [])
        self.assertEqual(result['evidence_overview']['reason'], 'source_changed')

    def test_capture_wrapper_does_not_hide_multilingual_substance(self):
        root = self.make_project()
        write_page(root, 'wiki/captured.md', title='Исправление', page_type='log', scope='atlas',
                   body='# Исправление\nRelated: [[Wiki Index]]\n\nRouting metadata:\n'
                        'Confidence: high\n\nCapture draft:\n'
                        'Автоматический запуск отменён; нужна ручная проверка.\n')
        result = Vault(root).project_briefing('atlas')
        overview = result.get('evidence_overview', {})
        self.assertEqual(overview.get('status'), 'unverified')
        self.assertEqual(overview['items'][0]['text'],
                         'Автоматический запуск отменён; нужна ручная проверка.')
        self.assert_bound(root, result)

    def test_long_paragraph_is_not_cut_before_its_qualifier(self):
        root = self.make_project()
        write_page(root, 'wiki/long.md', title='Long record', page_type='log', scope='atlas',
                   body='Deployment succeeded. ' + 'Context ' * 200 + 'Actually this was only a simulation.\n')
        result = Vault(root).project_briefing('atlas')
        self.assertEqual(result['evidence_overview']['items'], [])

    def test_overview_matches_closed_mcp_contract(self):
        from jsonschema import validate
        from second_brain_mcp.tool_contracts_updates import PROJECT_BRIEFING_SCHEMA
        root = self.make_project()
        write_page(root, 'wiki/action.md', title='Work to inspect', page_type='task', scope='atlas',
                   body='- [ ] Inspect service readiness.\n')
        result = Vault(root).project_briefing('atlas')
        validate(result, PROJECT_BRIEFING_SCHEMA)
        self.assertEqual(result['evidence_overview']['returned'], 1)
