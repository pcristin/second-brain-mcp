"""Bounded candidate claims retain context and never establish truth themselves."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_project_briefing import write_page
from test_read_verification import ChoiceClient
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault


class BriefingCandidateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.client = ChoiceClient()
        self.vault = Vault(self.root, typesafe_client=self.client,
                           triage_config=TriageConfig(enabled=True, credential_fingerprint='test'))
        write_page(self.root, 'wiki/projects/atlas.md', title='Atlas', page_type='project', scope='atlas')
        self.env = patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'})
        self.env.start()
        self.addCleanup(self.env.stop)

    def decision(self, name, text, date='2026-10-19'):
        path = f'wiki/decisions/{name}.md'
        write_page(self.root, path, title=name, page_type='decision', scope='atlas',
                   extra=f'valid_from: {date}', body=text + '\n')
        return path

    def briefing(self, limit=3):
        return self.vault.project_briefing('atlas', as_of='2026-10-19', limit=limit)

    def test_compound_candidate_splits_exact_sentences_with_full_citation_and_source(self):
        paragraph = 'Owner selected the encrypted archive store. Atlas keeps one verified backup.'
        path = self.decision('backup', paragraph)
        result = self.briefing()
        self.assertEqual([row['text'] for row in result['current_decisions']],
                         ['Owner selected the encrypted archive store.', 'Atlas keeps one verified backup.'])
        citations = {row['id']: row for row in result['citations']}
        for row in result['current_decisions']:
            citation = citations[row['citation_ids'][0]]
            self.assertEqual(citation['excerpt'], paragraph + '\n')
            self.assertEqual(citation['path'], path)
        state = self.client.calls[0][0]
        source = next(source for source in state['sources'] if source['path'] == path)
        self.assertIn(paragraph, source['text'])

    def test_first_opportunity_per_document_precedes_extra_fragments(self):
        self.decision('a-backup', 'Atlas uses encrypted storage. Atlas keeps one archive. Atlas has a recovery guide.')
        self.decision('b-repository', 'The application repository is separate.', '2026-10-18')
        self.decision('c-runtime', 'The service runs from the application root.', '2026-10-17')
        result = self.briefing()
        self.assertEqual([row['text'] for row in result['current_decisions']], [
            'Atlas uses encrypted storage.', 'The application repository is separate.',
            'The service runs from the application root.'])
        state = self.client.calls[0][0]
        self.assertEqual(len(state['sources']), 4)
        self.assertTrue(result['coverage']['truncated'])

    def test_oversized_paragraph_can_offer_bounded_exact_fact_without_source_truncation(self):
        first = 'Effective 2026-10-19, the local repository split was deployed.'
        remainder = 'The archive retains ' + ', '.join(f'record-{i}' for i in range(150)) + '.'
        paragraph = first + ' ' + remainder
        self.decision('split', paragraph)
        result = self.briefing(limit=1)
        self.assertEqual([row['text'] for row in result['current_decisions']], [first])
        self.assertTrue(any(paragraph in source['text'] for source in self.client.calls[0][0]['sources']))

    def test_repeated_exact_fact_does_not_consume_multiple_slots(self):
        self.decision('repeated', 'Atlas uses SQLite. Atlas uses SQLite. Atlas keeps one archive.')
        result = self.briefing()
        self.assertEqual([row['text'] for row in result['current_decisions']],
                         ['Atlas uses SQLite.', 'Atlas keeps one archive.'])

    def test_disabled_verification_preserves_compound_text(self):
        paragraph = 'Atlas uses SQLite. Atlas keeps one archive.'
        self.decision('backup', paragraph)
        with patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '0'}):
            result = self.briefing()
        self.assertEqual([row['text'] for row in result['current_decisions']], [paragraph])
        self.assertFalse(self.client.calls)

    def test_low_confidence_fragments_are_still_withheld(self):
        self.decision('backup', 'Atlas uses SQLite. Atlas keeps one archive.')
        evaluate = self.client.evaluate
        def uncertain(*args):
            response = evaluate(*args)
            for key, answer in response['answers'].items():
                if key.startswith('claim_'):
                    answer['confidence'] = .94
            return response
        self.client.evaluate = uncertain
        result = self.briefing()
        self.assertFalse(result['current_decisions'])
        self.assertEqual(len(result['verification']['withheld_items']), 2)

    def test_qualified_and_unknown_blocks_stay_whole(self):
        paragraphs = [
            'Atlas is deployed. However, only the test instance is deployed.',
            'Atlas is deployed. This is only a proposed end state.',
            'Atlas is deployed. Except during maintenance.',
            'Atlas is deployed. The deployment remains unverified.',
            'Plan: Atlas is deployed. Atlas uses SQLite.',
            'If approval arrives, Atlas is deployed. Atlas uses SQLite.',
            'As of 2025-01-01, Atlas was deployed. Atlas uses SQLite.',
            'Atlas uses SQLite. Additional retained context. Additional retained context.',
            'Was deployment approved? Atlas is deployed.',
            'Atlas работает. Однако проверена только тестовая среда.',
            'План: Atlas развёрнут. Архив хранится отдельно.',
            'Atlas развёрнут. Это верно только для тестовой среды.',
            'Atlas работает. Если проверка пройдёт, архив будет перенесён.',
            'Atlas is deployed (see Dr. Smith). Atlas uses SQLite.',
            'Atlas is deployed. All statements above describe a simulation.',
        ]
        for paragraph in paragraphs:
            with self.subTest(paragraph=paragraph):
                self.decision('guarded', paragraph)
                result = self.briefing()
                self.assertEqual([row['text'] for row in result['current_decisions']], [paragraph])

    def test_retrospective_and_restrictive_followups_cannot_detach_current_assertion(self):
        paragraphs = [
            'Atlas is deployed. Deployment is limited to test environments.',
            'Atlas is deployed. Validation covers staging only.',
            'Atlas is deployed. All statements are historical.',
            'Atlas is deployed. Above claims are unconfirmed.',
            'Atlas is deployed. Deployment status is provisional.',
            'Atlas is deployed. Deployment status is unverified.',
            'Atlas is deployed. Deployment status has not been verified.',
            'Atlas is deployed. Both services are unverified.',
            'In 2020 Atlas was deployed. Beacon uses the same infrastructure.',
            'Before launch, Atlas uses SQLite. Backups are disabled.',
            'До запуска Atlas использует SQLite. Архив хранится отдельно.',
            'Atlas развёрнут. Статус развёртывания не проверен.',
            'Atlas развёрнут. Развёртывание ограничено тестовой средой.',
            'Atlas развёрнут. Проверка касается только тестовой среды.',
            'Atlas развёрнут. Все утверждения относятся к прошлому.',
            'Atlas развёрнут. Указанные утверждения не подтверждены.',
        ]
        for paragraph in paragraphs:
            with self.subTest(paragraph=paragraph):
                self.decision('qualification', paragraph)
                result = self.briefing(limit=1)
                self.assertEqual([row['text'] for row in result['current_decisions']], [paragraph])

    def test_russian_negation_dates_decimal_and_url_remain_in_exact_candidates(self):
        first = 'Архив с 2026-10-19 не хранится на рабочем сервере.'
        second = 'Проверка использует порог 0.95 и адрес https://example.test/v1.2.'
        self.decision('russian', first + ' ' + second)
        result = self.briefing()
        self.assertEqual([row['text'] for row in result['current_decisions']], [first, second])


if __name__ == '__main__':
    unittest.main()
