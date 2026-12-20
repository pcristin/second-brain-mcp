"""Regressions for real save/retrieval failure paths; no provider calls."""
import os
from datetime import datetime, timezone
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from test_read_verification import ChoiceClient
from second_brain_mcp.vault import Vault
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.read_verification import verify
from second_brain_mcp.tool_executor import ToolExecutor


class WorkflowReliabilityTests(GitVaultTestCase):
    def test_different_body_or_metadata_is_not_a_duplicate(self):
        args = dict(title='Atlas', content='Atlas uses SQLite.')
        first = self.vault.save_memory(**args)
        second = self.vault.save_memory(**{**args, 'content': 'Atlas uses PostgreSQL.'})
        third = self.vault.save_memory(**{**args, 'scope': 'another-project'})
        self.assertEqual(len({r['path'] for r in (first, second, third)}), 3)
        retry = self.vault.save_memory(**{**args, 'content': 'Atlas uses PostgreSQL.'})
        self.assertEqual(retry['path'], second['path'])

    def test_commit_failure_can_be_retried_without_losing_the_page(self):
        lock = self.write('.git/index.lock', 'held')
        args = dict(title='Interrupted save', content='Atlas uses SQLite.')
        result = ToolExecutor(self.vault).execute('save_memory', args)
        lock.unlink()
        retry = self.vault.save_memory(**args)
        self.assertEqual(self.git('show', 'HEAD:'+retry['path']), (self.root/retry['path']).read_text().strip())
        self.assertEqual(self.git('diff', '--cached', '--name-only'), '')

    def test_save_preserves_unrelated_staged_work(self):
        self.write('unrelated.txt', 'operator draft')
        self.git('add', 'unrelated.txt')
        self.vault.save_memory(title='Atlas', content='Atlas uses SQLite.')
        self.assertNotIn('unrelated.txt', self.git('diff-tree', '--no-commit-id', '--name-only', '-r', 'HEAD').splitlines())
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'unrelated.txt')

    def configure_verifier(self):
        env = patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION':'1'})
        env.start(); self.addCleanup(env.stop)
        self.client = ChoiceClient()
        self.vault = Vault(self.root, write_enabled=True, triage_config=TriageConfig(enabled=True, credential_fingerprint='fixture'), typesafe_client=self.client)
        self.write('wiki/atlas.md', '---\ntitle: Atlas\ntype: project\nprivacy: personal\n---\nAtlas was deployed successfully.\n')
        return dict(query='Is Atlas deployed?', evidence_paths=['wiki/atlas.md'])

    def test_broken_ledger_does_not_break_retrieval(self):
        self.configure_verifier()
        TriageStore(self.root)
        self.write('.second-brain-state/triage.sqlite3', b'broken')
        result = ToolExecutor(self.vault).execute('recall_context', {'query':'Atlas', 'mode':'fast', 'limit':2})
        self.assertFalse(result.is_error)
        self.assertTrue(result.structured_content['recommended_context'])
        self.assertEqual(result.structured_content['verification']['status'], 'unavailable')

    def test_unrelated_save_preserves_source_bound_cache(self):
        args = self.configure_verifier()
        verify(self.vault, **args)
        self.vault.save_memory(title='Garden', content='Tomatoes need sunlight.')
        result = verify(self.vault, **args, allow_provider=False)
        self.assertTrue(result['cache_hit'])
        self.assertEqual(len(self.client.calls), 1)

    def test_cache_miss_explicitly_requires_a_caller_action(self):
        args = self.configure_verifier()
        result = verify(self.vault, **args, allow_provider=False)
        self.assertEqual(result['status'], 'unchecked')
        self.assertIn('verification_not_requested', result['warnings'])
        self.assertEqual(self.client.calls, [])

    def test_exhausted_budget_keeps_unchecked_evidence(self):
        self.configure_verifier()
        TriageStore(self.root).configure_budget(1, datetime.now(timezone.utc))
        items = [{'path':'wiki/atlas.md', 'title':'Atlas', 'rank_signals':['lexical']}]
        with patch.object(Vault, 'recall_context', return_value={'mode':'lexical_only','recommended_context':items,'related_context':[],'missing_signals':[]}):
            result = self.vault.answer_context('Is Atlas deployed?')
        self.assertEqual(result['status'], 'verification_unavailable')
        self.assertFalse(result['missing_context'])
        self.assertTrue(result['unchecked_citations'])
        self.assertEqual(result['citations'], [])
        self.assertIn('local_budget_exhausted', result['verification']['warnings'])

    def test_precommit_failure_rolls_back_page_indexes_and_log(self):
        before = {p.relative_to(self.root):p.read_bytes() for p in (self.root/'wiki').rglob('*.md')}
        with patch('second_brain_mcp.memory_operations.commit_exact_paths', side_effect=OSError('failed')):
            with self.assertRaises(ValueError):
                self.vault.save_memory(title='Rollback', content='A durable fact.')
        after = {p.relative_to(self.root):p.read_bytes() for p in (self.root/'wiki').rglob('*.md')}
        self.assertEqual(before, after)
        result = self.vault.save_memory(title='Rollback', content='A durable fact.')
        self.assertTrue(result['commit']['committed'])

    def test_process_interruption_is_recovered_before_retry(self):
        class Crash(BaseException):pass
        def interrupt(point):
            if point.startswith('after_replace:'):raise Crash()
        args = dict(title='Crash recovery', content='Preserve this fact.')
        with patch('second_brain_mcp.memory_operations._fault_point', side_effect=interrupt):
            with self.assertRaises(Crash):self.vault.save_memory(**args)
        fresh = Vault(self.root, write_enabled=True)
        result = fresh.save_memory(**args)
        self.assertTrue(result['commit']['committed'])
        self.assertEqual(len(list((self.root/'wiki').rglob('*crash-recovery.md'))), 1)
        self.assertIn('Preserve this fact.', self.git('show', 'HEAD:'+result['path']))

    def test_legacy_git_commit_preserves_unrelated_staging(self):
        self.write('unrelated.txt', 'operator draft');self.git('add','unrelated.txt')
        self.write('wiki/legacy.md', '# Legacy\n')
        result = self.vault._git_commit_without_triage(['wiki/legacy.md'], 'legacy')
        self.assertTrue(result['committed'])
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'unrelated.txt')

    def test_owner_can_still_create_protected_memory_types(self):
        result = self.vault.save_memory(title='Goal', content='Finish Atlas.', page_type='goal')
        self.assertTrue(result['commit']['committed'])

    def test_small_save_with_large_existing_shared_log(self):
        self.write('wiki/log.md', '# Log\n'+'Existing history.\n'*70000)
        self.git('add', 'wiki/log.md');self.git('commit','-qm','large history')
        before = (self.root/'wiki/log.md').read_bytes()
        result = self.vault.save_memory(title='Small addition', content='A small new fact.')
        self.assertTrue(result['commit']['committed'])
        self.assertTrue((self.root/'wiki/log.md').read_bytes().startswith(before))

    def test_duplicate_does_not_commit_operator_index_draft(self):
        args = dict(title='Atlas', content='Atlas uses SQLite.')
        self.vault.save_memory(**args)
        before = self.git('rev-parse', 'HEAD')
        with (self.root/'wiki/index.md').open('a') as handle:handle.write('Operator unfinished draft\n')
        self.git('add', 'wiki/index.md')
        retry = self.vault.save_memory(**args)
        self.assertFalse(retry['commit']['committed'])
        self.assertEqual(self.git('rev-parse','HEAD'), before)
        self.assertEqual(self.git('diff','--cached','--name-only'), 'wiki/index.md')

    def test_excluded_source_is_not_returned_as_unchecked_citation(self):
        self.configure_verifier()
        self.write('wiki/atlas.md', '---\nprivacy: sensitive\n---\nAtlas acquisition details are private.\n')
        items = [{'path':'wiki/atlas.md','title':'Atlas','rank_signals':['lexical']}]
        with patch.object(Vault,'recall_context',return_value={'mode':'lexical_only','recommended_context':items,'related_context':[],'missing_signals':[]}):
            result = self.vault.answer_context('Atlas acquisition details')
        self.assertFalse(result.get('unchecked_citations'))
        self.assertNotEqual(result['status'], 'answered')

    def test_provider_failure_with_changed_evidence_does_not_expose_stale_citations(self):
        from second_brain_mcp.typesafe_client import TypeSafeError
        self.configure_verifier()
        self.client.change = lambda:self.write('wiki/atlas.md', 'Atlas is no longer deployed.')
        self.client.fail = TypeSafeError('transient')
        items = [{'path':'wiki/atlas.md','title':'Atlas','rank_signals':['lexical']}]
        with patch.object(Vault,'recall_context',return_value={'mode':'lexical_only','recommended_context':items,'related_context':[],'missing_signals':[]}):
            result = self.vault.answer_context('Is Atlas deployed?')
        self.assertFalse(result.get('unchecked_citations'))
