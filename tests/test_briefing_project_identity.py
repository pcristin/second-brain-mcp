"""Registered identities own scopes; legacy project notes are evidence, not identities."""
import tempfile
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch
from test_project_briefing import write_page
from second_brain_mcp.vault import Vault


class RegisteredBriefingTests(unittest.TestCase):
    def test_worker_uses_same_alias_membership_as_briefing(self):
        from test_read_verification import ChoiceClient
        from second_brain_mcp.triage_config import TriageConfig
        from second_brain_mcp.project_state_worker import advance
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'}):
            root = Path(temporary)
            write_page(root, 'wiki/projects/registered.md', title='Second Brain', page_type='project', scope='Second Brain',
                       extra='entity_kind: project_definition\nproject_id: 11111111-1111-1111-1111-111111111111\naliases_json: ["second-brain"]\ndefinition_paths_json: []')
            for index in range(12):
                write_page(root, f'wiki/context-{index}.md', title='Context', page_type='note', scope='second-brain')
            write_page(root, 'wiki/decisions/new.md', title='Backup decision', page_type='decision', scope='second-brain',
                       extra='valid_from: 2026-10-19', body='Remote backup is enabled.\n')
            client = ChoiceClient()
            vault = Vault(root, typesafe_client=client, triage_config=TriageConfig(enabled=True, credential_fingerprint='test'))
            first = vault.project_briefing('Second Brain', as_of='2026-10-19')
            self.assertEqual(first['coverage']['documents_in_scope'], 14)
            self.assertFalse(first['current_decisions'])
            self.assertGreater(advance(vault, max_batches=20)['processed'], 0)
            final = vault.project_briefing('Second Brain', as_of='2026-10-19')
            self.assertTrue(final['current_decisions'])
            self.assertTrue(final['verification']['coverage']['complete'])
            examined = {source['path'] for state, _ in client.calls for source in state['sources']}
            self.assertEqual(len(examined), 14)

    def test_registered_alias_scopes_include_legacy_notes_and_decisions(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_page(root, 'wiki/projects/registered.md', title='Second Brain', page_type='project', scope='Second Brain',
                       extra='entity_kind: project_definition\nproject_id: 11111111-1111-1111-1111-111111111111\naliases_json: ["second-brain", "secondbrain"]\ndefinition_paths_json: []')
            for index, scope in enumerate(('second-brain', 'SECONDBRAIN')):
                write_page(root, f'wiki/decisions/new-{index}.md', title='Backup decision', page_type='decision', scope=scope,
                           extra='valid_from: 2026-10-19', body='Remote backup is enabled.\n')
            result = Vault(root).project_briefing('Second Brain', as_of='2026-10-19')
            self.assertEqual(result['coverage']['documents_in_scope'], 3)
            self.assertTrue(result['current_decisions'])

    def test_alias_scope_collisions_do_not_cross_projects(self):
        for other_scope, other_alias in [('other', 'shared'), ('shared', 'other')]:
            with self.subTest(other_scope=other_scope), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                for number, scope, alias in [(1, 'atlas', 'shared'), (2, other_scope, other_alias)]:
                    write_page(root, f'wiki/projects/p{number}.md', title=f'Project {number}', page_type='project', scope=scope,
                               extra=f'entity_kind: project_definition\nproject_id: {number}1111111-1111-1111-1111-111111111111\naliases_json: ["{alias}"]\ndefinition_paths_json: []')
                write_page(root, 'wiki/decisions/ambiguous.md', title='Ambiguous', page_type='decision', scope='shared',
                           body='Unassigned backup is enabled.\n')
                for number in (1, 2):
                    result = Vault(root).project_briefing(f'Project {number}', as_of='2026-10-19')
                    self.assertEqual(result['coverage']['documents_in_scope'], 1)
                    self.assertFalse(result['current_decisions'])

    def test_explicit_memberships_override_alias_and_canonical_scope_fallback(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            ids = {number: f'{number}1111111-1111-1111-1111-111111111111' for number in (1, 2)}
            for number in (1, 2):
                write_page(root, f'wiki/projects/p{number}.md', title=f'Project {number}', page_type='project', scope=f'project-{number}',
                           extra=f'entity_kind: project_definition\nproject_id: {ids[number]}\naliases_json: ["alias-{number}"]\ndefinition_paths_json: []')
            for index, scope in enumerate(('project-1', 'alias-1')):
                membership = json.dumps([{'project_id': ids[2], 'citations': []}])
                write_page(root, f'wiki/decisions/member-{index}.md', title='Owned by project 2', page_type='decision', scope=scope,
                           extra=f'project_memberships_json: {membership}', body='Project 2 backup is enabled.\n')
            self.assertEqual(Vault(root).project_briefing('Project 1')['coverage']['documents_in_scope'], 1)
            self.assertEqual(Vault(root).project_briefing('Project 2')['coverage']['documents_in_scope'], 3)

    def test_legacy_project_notes_do_not_hide_new_explicitly_scoped_decisions(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_page(root, 'wiki/projects/registered.md', title='Atlas', page_type='project', scope='atlas',
                       extra='entity_kind: project_definition\nproject_id: 11111111-1111-1111-1111-111111111111\naliases_json: []\ndefinition_paths_json: []')
            write_page(root, 'wiki/projects/old-audit.md', title='Prior audit', page_type='project', scope='atlas')
            write_page(root, 'wiki/decisions/new.md', title='New decision', page_type='decision', scope='atlas',
                       extra='valid_from: 2026-10-19', body='Atlas uses SQLite.\n')
            result = Vault(root).project_briefing('Atlas', as_of='2026-10-19')
            self.assertIn('Atlas uses SQLite.', [r['text'] for r in result['current_decisions']])
            self.assertEqual(result['coverage']['documents_in_scope'], 3)

    def test_two_registered_projects_sharing_scope_remain_ambiguous(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for number in (1, 2):
                write_page(root, f'wiki/projects/p{number}.md', title=f'Atlas{number}', page_type='project', scope='shared',
                           extra=f'entity_kind: project_definition\nproject_id: {number}1111111-1111-1111-1111-111111111111\naliases_json: []\ndefinition_paths_json: []')
            write_page(root, 'wiki/decisions/unknown.md', title='Unassigned', page_type='decision', scope='shared',
                       body='Gateway uses SQLite.\n')
            result = Vault(root).project_briefing('Atlas1')
            self.assertEqual(result['coverage']['documents_in_scope'], 1)
            self.assertFalse(result['current_decisions'])
