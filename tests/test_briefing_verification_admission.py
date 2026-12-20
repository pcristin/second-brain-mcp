"""Display limits must not let unverifiable rows starve bounded current claims."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_project_briefing import write_page
from test_read_verification import ChoiceClient
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault


class VerificationAdmissionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.client = ChoiceClient()
        self.vault = Vault(self.root, typesafe_client=self.client,
                           triage_config=TriageConfig(enabled=True, credential_fingerprint='test'))
        write_page(self.root, 'wiki/projects/atlas.md', title='Atlas', page_type='project', scope='atlas')

    def decisions(self):
        self.long_text = 'Atlas uses SQLite. ' + 'Additional retained context. ' * 50
        self.short_text = 'Backup is enabled.'
        write_page(self.root, 'wiki/decisions/new.md', title='Newest long decision', page_type='decision', scope='atlas',
                   extra='valid_from: 2026-10-19', body=self.long_text + '\n')
        write_page(self.root, 'wiki/decisions/earlier.md', title='Earlier bounded fact', page_type='decision', scope='atlas',
                   extra='valid_from: 2026-10-18', body=self.short_text + '\n')

    def test_limit_one_verifies_shorter_fact_without_truncating_or_losing_counterevidence(self):
        self.decisions()
        with patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'}):
            result = self.vault.project_briefing('atlas', as_of='2026-10-19', limit=1)
        self.assertEqual([row['text'] for row in result['current_decisions']], [self.short_text])
        self.assertEqual(len(self.client.calls), 1)
        state = self.client.calls[0][0]
        self.assertEqual([claim['text'] for claim in state['claims']], [self.short_text])
        self.assertEqual({source['path'] for source in state['sources']},
                         {'wiki/projects/atlas.md', 'wiki/decisions/new.md', 'wiki/decisions/earlier.md'})
        citation_ids = result['current_decisions'][0]['citation_ids']
        citation = next(c for c in result['citations'] if c['id'] in citation_ids)
        self.assertEqual(citation['excerpt'], self.short_text + '\n')
        self.assertTrue(result['coverage']['truncated'])

    def test_verification_disabled_preserves_existing_recent_first_order(self):
        self.decisions()
        with patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '0'}):
            result = self.vault.project_briefing('atlas', as_of='2026-10-19', limit=1)
        self.assertEqual([row['text'] for row in result['current_decisions']], [self.long_text])
        self.assertFalse(self.client.calls)

    def test_limit_one_prioritizes_bounded_action(self):
        long_action = '- [ ] Review ' + 'all retained context ' * 70
        short_action = '- [ ] Check backup recovery.'
        for name, body in [('a-long', long_action), ('z-short', short_action)]:
            write_page(self.root, f'wiki/{name}.md', title=name, page_type='task', scope='atlas', body=body+'\n')
        with patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'}):
            result = self.vault.project_briefing('atlas', as_of='2026-10-19', limit=1)
        self.assertEqual([row['text'] for row in result['next_actions']], [short_action])
        self.assertEqual([claim['text'] for claim in self.client.calls[0][0]['claims']], [short_action])

    def test_oversized_only_fact_remains_withheld_without_shortening(self):
        self.decisions()
        (self.root/'wiki/decisions/earlier.md').unlink()
        with patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'}):
            result = self.vault.project_briefing('atlas', as_of='2026-10-19', limit=1)
        self.assertFalse(result['current_decisions'])
        self.assertEqual([row['text'] for row in result['verification']['withheld_items']], [self.long_text])
        self.assertTrue(all(not state['claims'] for state, _ in self.client.calls))
