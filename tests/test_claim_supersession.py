"""Supersession links, not serialized empty lists, determine claim status."""
import os
from unittest.mock import patch

from triage_test_support import GitVaultTestCase
from test_project_briefing import write_page
from second_brain_mcp.claim_extraction import extract_page_intelligence
from second_brain_mcp.frontmatter import parse_frontmatter
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault


class ClaimSupersessionTests(GitVaultTestCase):
    def test_empty_and_nonempty_links_have_correct_status(self):
        cases = [('', 'current'), ('[]', 'current'), ('null', 'current'),
                 ('"[]"', 'current'), ('[ ]', 'current'),
                 ('wiki/new.md', 'superseded'), ('["wiki/new.md"]', 'superseded'),
                 ('[wiki/new.md]', 'superseded'), ('\n  - wiki/new.md', 'superseded')]
        for value, expected in cases:
            for newline in ('\n', '\r\n'):
                with self.subTest(value=value, newline=repr(newline)):
                    text = ('---\ntitle: Backup\ntype: decision\nsuperseded_by: '+value+
                            '\n---\nBackup is enabled.\n').replace('\n', newline)
                    claims = extract_page_intelligence('wiki/backup.md', text).claims
                    self.assertTrue(claims)
                    self.assertEqual({claim.status for claim in claims}, {expected})

    def test_retraction_still_takes_precedence(self):
        text = ('---\ntitle: Backup\ntype: decision\nretracted_at: 2026-10-19\n'
                'superseded_by: []\n---\nBackup is enabled.\n')
        self.assertEqual({claim.status for claim in extract_page_intelligence('wiki/backup.md', text).claims}, {'retracted'})

    def test_update_memory_replacement_remains_admissible_in_current_briefing(self):
        write_page(self.root, 'wiki/projects/atlas.md', title='Atlas', page_type='project', scope='atlas')
        old_path = 'wiki/decisions/old.md'
        write_page(self.root, old_path, title='Old backup', page_type='decision', scope='atlas',
                   extra='valid_from: 2026-10-01', body='Atlas backup is disabled.\n')
        self.git('add', 'wiki')
        self.git('commit', '-qm', 'Initial backup decision')
        with patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '0'}):
            vault = Vault(self.root, write_enabled=True, triage_config=TriageConfig(enabled=False))
            result = vault.update_memory(
                operation_id='backup-current', previous_paths=[old_path], expected_hashes={old_path: self.hash(old_path)},
                title='Current backup', content='Atlas backup is enabled.', reason='Verified recovery.',
                scope='atlas', effective_at='2026-10-19')
            self.assertEqual(result['outcome'], 'applied')
            replacement = (self.root / result['path']).read_text()
            self.assertEqual(parse_frontmatter(replacement)['superseded_by'], '[]')
            self.assertEqual({claim.status for claim in extract_page_intelligence(result['path'], replacement).claims}, {'current'})
            previous = (self.root / old_path).read_text()
            self.assertEqual({claim.status for claim in extract_page_intelligence(old_path, previous).claims}, {'superseded'})
            briefing = vault.project_briefing('atlas', as_of='2026-10-19')
            self.assertEqual([item['text'] for item in briefing['current_decisions']], ['Atlas backup is enabled.'])
            current_citations = {cid for item in briefing['current_decisions'] for cid in item['citation_ids']}
            self.assertEqual({c['path'] for c in briefing['citations'] if c['id'] in current_citations}, {result['path']})
