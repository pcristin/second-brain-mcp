"""Current openings cannot bypass rejected claims elsewhere on their page."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_project_briefing import write_page
from test_read_verification import ChoiceClient
from second_brain_mcp.project_briefing_reviews import build_project_briefing
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault


class CurrentOpeningTests(unittest.TestCase):
    opening = 'Atlas retains one standard backup and one encrypted backup.'
    history = 'The owner prefers routine cleanup. Nine old archives were deleted.'
    path = 'wiki/decisions/retention.md'

    def assemble(self, claims, *, enabled=True, date='2026-10-11', conflicts=None):
        text = self.opening + '\n\n## Cleanup history\n' + self.history + '\n'
        source = {'path': self.path, 'title': 'Retention', 'text': text,
                  'raw': text.encode(), 'metadata': {'type': 'decision', 'valid_from': date}}
        return build_project_briefing(
            {'as_of': '2026-10-19', 'since': '', 'comparison_period': 'unspecified', 'limit': 5},
            selected={'path': 'wiki/projects/atlas.md', 'scope': 'atlas'},
            selected_documents=[source],
            selection={'current': [{'path': self.path, 'claims': claims}],
                       'historical': [], 'conflicts': conflicts or []},
            review_items=[], review_sources={}, scope_is_unique=True,
            generation=1, coverage={}, warnings=[], include_recorded_candidates=enabled,
        )

    def claim(self, **updates):
        return {'subject': 'The owner', 'relation': 'prefers', 'value': 'routine cleanup',
                'scope': 'atlas', 'valid_from': '2026-10-11', **updates}

    def test_existing_eligible_claim_does_not_suppress_exact_opening(self):
        result = self.assemble([self.claim()])
        self.assertEqual(result['current_decisions'][0]['text'], self.opening)
        row = result['current_decisions'][0]
        citation = next(c for c in result['citations'] if c['id'] in row['citation_ids'])
        self.assertEqual(citation['excerpt'], self.opening + '\n')
        self.assertEqual(citation['path'], self.path)
        self.assertEqual((citation['line_start'], citation['line_end']), (1, 1))

    def test_retention_opening_keeps_its_qualification_and_original_citation(self):
        self.opening = (
            'Atlas keeps four daily map exports and two weekly map exports. '
            'The team chose four exports for the spring atlas, replacing the prior seven. '
            'The map worker runs each night. '
            'Projection checks are required. '
            'Ask the cartographer before extending the schedule.'
        )
        result = self.assemble([self.claim()])
        self.assertEqual(result['current_decisions'][0]['text'],
                         'Atlas keeps four daily map exports and two weekly map exports. '
                         'The team chose four exports for the spring atlas, replacing the prior seven.')
        row = result['current_decisions'][0]
        citation = next(c for c in result['citations'] if c['id'] in row['citation_ids'])
        self.assertEqual(citation['excerpt'], self.opening + '\n')

    def test_any_rejected_claim_blocks_opening_even_beside_eligible_claim(self):
        for rejected in [self.claim(status='closed'), self.claim(status='superseded'),
                         self.claim(valid_until='2026-10-19'),
                         self.claim(valid_from='2026-10-20'),
                         self.claim(value='uncitable value')]:
            with self.subTest(rejected=rejected):
                result = self.assemble([self.claim(), rejected])
                self.assertNotIn(self.opening, [r['text'] for r in result['current_decisions']])

    def test_conflicting_claim_cannot_return_as_opening(self):
        conflict = {'scope': 'atlas', 'subject': 'The owner', 'relation': 'prefers',
                    'values': [{'value': 'routine cleanup', 'paths': [self.path]}]}
        result = self.assemble([self.claim()], conflicts=[conflict])
        self.assertEqual(result['current_decisions'], [])
        # A partial selection still blocks the opening. It cannot substantiate
        # a conflict by itself.
        self.assertEqual(result['conflicts'], [])
        self.assertIn('uncited_conflict', result['warnings'])

    def test_undated_page_cannot_gain_an_opening_from_dated_claim(self):
        result = self.assemble([self.claim()], date='')
        self.assertEqual([r['text'] for r in result['current_decisions']], [self.history])

    def test_disabled_verification_preserves_existing_claim_selection(self):
        result = self.assemble([self.claim()], enabled=False)
        self.assertEqual([r['text'] for r in result['current_decisions']], [self.history])

    def test_real_extraction_prioritizes_opening_and_retains_full_counterevidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            client = ChoiceClient()
            vault = Vault(root, typesafe_client=client,
                          triage_config=TriageConfig(enabled=True, credential_fingerprint='test'))
            write_page(root, 'wiki/projects/atlas.md', title='Atlas', page_type='project', scope='atlas')
            write_page(root, self.path, title='Retention', page_type='decision', scope='atlas',
                       extra='valid_from: 2026-10-11',
                       body=self.opening + '\n\n## Cleanup history\n' + self.history + '\n')
            write_page(root, 'wiki/decisions/old.md', title='Old retention', page_type='decision',
                       scope='atlas', extra='valid_from: 2026-10-01\nvalid_until: 2026-10-11',
                       body='Atlas retains thirty archives.\n')
            with patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'}):
                result = vault.project_briefing('atlas', as_of='2026-10-19', limit=1)
            self.assertEqual([r['text'] for r in result['current_decisions']], [self.opening])
            state = client.calls[0][0]
            self.assertEqual([c['text'] for c in state['claims']], [self.opening])
            self.assertEqual({s['path'] for s in state['sources']},
                             {'wiki/projects/atlas.md', self.path, 'wiki/decisions/old.md'})
            source = next(s for s in state['sources'] if s['path'] == self.path)
            self.assertEqual(source['text'],
                             '\n' + self.opening + '\n\n## Cleanup history\n' + self.history + '\n')


if __name__ == '__main__':
    unittest.main()
