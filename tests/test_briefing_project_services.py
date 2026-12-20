"""Explicit service ports preserve reads, transactions and source invalidation."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from second_brain_mcp.mutation_coordinator import MutationCoordinator
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_evidence import safe_evidence_path
from second_brain_mcp.verification_context import VerificationContext
from second_brain_mcp.vault_briefing import BriefingService
from second_brain_mcp.vault_projects import ProjectService
from tests.test_project_briefing import structured_claim_page, write_page


class ExplicitServiceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.locks = MutationCoordinator(self.root)
        self.context = VerificationContext(self.root, TriageConfig(enabled=False), None,
                                           self.locks.read_snapshot)

    def briefing(self, reviews=None, context=None):
        return BriefingService(
            root=self.root, verification=context or self.context,
            safe_path=lambda path: safe_evidence_path(self.root, path),
            list_reviews=reviews or (lambda **kwargs: {'status': 'ok', 'items': [], 'total': 0}),
        )

    def seed(self):
        write_page(self.root, 'wiki/projects/atlas.md', title='Atlas', page_type='project', scope='atlas')
        structured_claim_page(self.root, 'wiki/decisions/route.md', title='Atlas route',
                              scope='atlas', subject='Atlas route', relation='uses', value='SQLite')

    def test_briefing_runs_without_vault_or_write_capability(self):
        self.seed()
        service = self.briefing()
        result = service.project_briefing('atlas', as_of='2026-10-19')
        self.assertIn('SQLite', str(result['current_decisions']))
        self.assertFalse(hasattr(service, '_require_write'))
        self.assertFalse(hasattr(service, 'vault'))

    def test_review_generation_change_retries_through_explicit_ports(self):
        self.seed()
        reads = []
        service = self.briefing()
        def review_snapshot(generation):
            if not reads:
                reads.append(generation)
                with self.locks.canonical_mutation():
                    target = self.root / 'wiki/decisions/route.md'
                    target.write_text(target.read_text().replace('SQLite', 'PostgreSQL'))
            return service.review_pages(generation)
        result = self.briefing().project_briefing('atlas', review_snapshot_hook=review_snapshot)
        self.assertEqual(result['coverage']['retries'], 1)
        self.assertIn('PostgreSQL', str(result['current_decisions']))
        self.assertNotIn('SQLite', str(result))

    def test_project_write_guard_runs_before_any_storage(self):
        def deny():
            raise ValueError('write disabled')
        service = ProjectService(root=self.root, read_snapshot=self.locks.read_snapshot,
                                 require_write=deny, after_commit=lambda: self.fail('refresh'))
        with self.assertRaisesRegex(ValueError, 'write disabled'):
            service.register_project(name='Atlas', operation_id='atlas', expected_hashes={})
        self.assertEqual(list(self.root.iterdir()), [])

    def test_project_transaction_is_idempotent_and_refresh_observes_committed_state(self):
        def git(*args):
            return subprocess.check_output(['git', '-C', str(self.root), *args], stderr=subprocess.DEVNULL).decode().strip()
        git('init', '-q'); git('config', 'user.email', 'test@example.invalid')
        git('config', 'user.name', 'Test'); git('commit', '--allow-empty', '-qm', 'initial')
        refreshed = []
        service = None
        def refresh():
            # Taking a snapshot here must not deadlock on the transaction's locks.
            refreshed.append((git('rev-parse', 'HEAD'), service.list_projects()['projects']))
        service = ProjectService(root=self.root, read_snapshot=self.locks.read_snapshot,
                                 require_write=lambda: None, after_commit=refresh)
        first = service.register_project(name='Atlas', operation_id='atlas', expected_hashes={})
        second = service.register_project(name='Atlas', operation_id='atlas', expected_hashes={})
        self.assertTrue(second['operation']['already_applied'])
        self.assertEqual(first['operation']['commit']['rev'], refreshed[0][0])
        self.assertEqual(refreshed[0], refreshed[1])
        self.assertEqual(refreshed[0][1][0]['name'], 'Atlas')

        from second_brain_mcp.vault import Vault
        vault = Vault(self.root, write_enabled=True)
        with patch.object(Vault, '_maybe_auto_reindex_embeddings', side_effect=RuntimeError('refresh failed')):
            with self.assertLogs('second_brain_mcp.mutation_embedding_refresh', level='WARNING'):
                result = vault.register_project(name='Other', operation_id='other', expected_hashes={})
        self.assertTrue(result['operation']['commit']['committed'])
        self.assertEqual(git('rev-parse', 'HEAD'), result['operation']['commit']['rev'])

    def test_verified_briefing_accepts_explicit_context(self):
        from tests.test_read_verification import ChoiceClient
        self.seed()
        client = ChoiceClient()
        context = VerificationContext(self.root, TriageConfig(enabled=True), client,
                                      self.locks.read_snapshot)
        with patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'}):
            result = self.briefing(context=context).project_briefing('atlas')
        self.assertEqual(result['verification']['status'], 'verified')
        self.assertTrue(result['current_decisions'])
        self.assertEqual(len(client.calls), 1)

    def test_large_briefing_persists_full_counterevidence_with_explicit_context(self):
        from tests.test_read_verification import ChoiceClient
        self.seed()
        for index in range(9):
            write_page(self.root, f'wiki/record-{index}.md', title=f'Atlas record {index}',
                       page_type='log', scope='atlas', body='An inspection was recorded.\n')
        client = ChoiceClient()
        context = VerificationContext(self.root, TriageConfig(enabled=True), client,
                                      self.locks.read_snapshot)
        with patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'}):
            result = self.briefing(context=context).project_briefing('atlas')
        self.assertEqual(result['current_decisions'], [])
        self.assertEqual(result['verification']['progress']['state'], 'pending')
        self.assertEqual(result['verification']['coverage']['requested_sources'], 11)
        self.assertEqual(client.calls, [])

    def test_workflow_runs_with_only_verification_context_and_checks_source_race(self):
        from second_brain_mcp.vault_workflow import WorkflowService
        from tests.test_workflow_judgments import WorkflowClient
        self.seed()
        client = WorkflowClient()
        context = VerificationContext(self.root, TriageConfig(enabled=True), client,
                                      self.locks.read_snapshot)
        service = WorkflowService(context)
        args = {'source_paths': ['wiki/decisions/route.md'], 'draft_text': 'Atlas uses SQLite.'}
        with patch.dict(os.environ, {'SECOND_BRAIN_JEV_WORKFLOW': '1'}):
            result = service.verify_consolidation(**args)
            self.assertTrue(result['safe_to_apply'])
            client.change = self.locks.increment_generation
            result = service.verify_consolidation(**{**args, 'draft_text': 'Another draft.'})
        self.assertFalse(result['safe_to_apply'])
        self.assertEqual(result['warnings'], ['source_changed'])
