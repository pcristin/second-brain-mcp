"""Persistence boundaries for original capture sources."""
from unittest.mock import patch
try:
    from .triage_test_support import GitVaultTestCase
    from .second_brain_test_support import FakeOpenAIClient
except ImportError:
    from triage_test_support import GitVaultTestCase
    from second_brain_test_support import FakeOpenAIClient
from second_brain_mcp.vault import Vault


class CaptureEvidenceGitTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.vault = Vault(self.root, write_enabled=True, openai_enabled=True,
                           openai_client=FakeOpenAIClient())

    def test_original_commit_precedes_draft_and_preserves_other_staged_work(self):
        self.write('unrelated.txt', 'operator work'); self.git('add', 'unrelated.txt')
        result = self.vault.capture_memory(content='Alpha original source.', purpose='record')
        source = result['capture_evidence']; path = source['path']
        self.assertTrue(source['commit']['committed'])
        self.assertEqual(self.git('show', 'HEAD:'+path), (self.root/path).read_text().strip())
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'unrelated.txt')
        self.assertNotIn('unrelated.txt', self.git('ls-tree', '-r', '--name-only', 'HEAD'))

    def test_failed_source_commit_blocks_drafting_and_removes_partial_source(self):
        with patch.object(Vault, '_git_commit', return_value={'committed': False}), \
             patch.object(Vault, '_draft_memory_with_retry') as draft:
            with self.assertRaisesRegex(RuntimeError, 'evidence commit failed'):
                self.vault.capture_memory(content='Alpha original source.', purpose='record')
        draft.assert_not_called()
        self.assertFalse(list((self.root/'raw').rglob('capture-*.md')))

    def test_actual_index_lock_failure_can_be_retried(self):
        lock = self.write('.git/index.lock', 'held')
        try:
            with self.assertRaises((ValueError, RuntimeError)):self.vault.capture_memory(content='Alpha source.', purpose='record')
        finally:lock.unlink()
        result = self.vault.capture_memory(content='Alpha source.', purpose='record')
        self.assertEqual(self.git('show','HEAD:'+result['capture_evidence']['path']),
                         (self.root/result['capture_evidence']['path']).read_text().strip())
        self.assertEqual(self.git('diff','--cached','--name-only'),'')

    def test_rejected_commit_rolls_back_only_its_index_entry_and_can_retry(self):
        self.write('unrelated.txt', 'operator work'); self.git('add', 'unrelated.txt')
        hook = self.write('.git/hooks/pre-commit', '#!/bin/sh\nexit 1\n')
        hook.chmod(0o700)
        with patch.object(Vault, '_draft_memory_with_retry') as draft:
            with self.assertRaisesRegex(RuntimeError, 'evidence commit failed'):
                self.vault.capture_memory(content='Alpha hook retry.', purpose='record')
        draft.assert_not_called()
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'unrelated.txt')
        self.assertFalse(list((self.root/'raw').rglob('capture-*.md')))
        hook.unlink()
        result = self.vault.capture_memory(content='Alpha hook retry.', purpose='record')
        self.assertTrue(result['capture_evidence']['commit']['committed'])
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'unrelated.txt')

    def test_exception_after_successful_commit_does_not_delete_original(self):
        original_commit = self.vault._git_commit
        def committed_then_error(paths, message):
            original_commit(paths, message)
            raise RuntimeError('post-commit callback failed')
        with patch.object(Vault, '_git_commit', side_effect=committed_then_error):
            with self.assertRaisesRegex(RuntimeError, 'post-commit'):
                self.vault.capture_memory(content='Alpha durable source.', purpose='record')
        files = list((self.root/'raw/sources').glob('capture-*.md'))
        self.assertEqual(len(files), 1)
        retry = self.vault.capture_memory(content='Alpha durable source.', purpose='record')
        self.assertEqual(retry['capture_evidence']['path'], files[0].relative_to(self.root).as_posix())

    def test_interrupted_existing_source_commit_is_retryable(self):
        result = self.vault.capture_memory(content='Alpha interrupted source.', purpose='record')
        rel = result['capture_evidence']['path']
        self.git('rm', '--cached', '--', rel)
        self.git('commit', '-m', 'simulate untracked retained source')
        hook = self.write('.git/hooks/pre-commit', '#!/bin/sh\nexit 1\n'); hook.chmod(0o700)
        with self.assertRaises(ValueError):
            self.vault.capture_memory(content='Alpha interrupted source.', purpose='record')
        self.assertTrue((self.root/rel).exists())
        self.assertEqual(self.git('diff', '--cached', '--name-only'), '')
        hook.unlink()
        retry = self.vault.capture_memory(content='Alpha interrupted source.', purpose='record')
        self.assertTrue(retry['capture_evidence']['commit']['committed'])

    def test_deleted_committed_source_is_not_silently_replaced(self):
        result = self.vault.capture_memory(content='Alpha deleted source.', purpose='record')
        (self.root/result['capture_evidence']['path']).unlink()
        with self.assertRaisesRegex(ValueError, 'committed capture evidence is missing'):
            self.vault.capture_memory(content='Alpha deleted source.', purpose='record')

    def test_committed_context_metadata_cannot_be_rewritten_on_retry(self):
        result = self.vault.capture_memory(content='Alpha original source.', purpose='record')
        path = self.root/result['capture_evidence']['path']
        original = path.read_text(); path.write_text(original.replace('trust_zone: external','trust_zone: canonical'))
        with self.assertRaisesRegex(ValueError,'evidence changed'):
            self.vault.capture_memory(content='Alpha original source.', purpose='record')

    def test_sensitive_privacy_is_retained_outside_git(self):
        result = self.vault.capture_memory(content='Private Alpha travel context.', privacy='sensitive', purpose='record')
        path = result['capture_evidence']['path']
        self.assertTrue(path.startswith('raw/inbox/'))
        self.assertTrue((self.root/path).exists())
        self.assertNotIn(path,self.git('ls-tree','-r','--name-only','HEAD').splitlines())

    def test_gitignored_original_is_retained_and_reused_without_force_add(self):
        self.write('.gitignore', 'raw/sources/**\n'); self.git('add', '.gitignore')
        self.git('commit', '-m', 'exclude originals from version control')
        self.write('unrelated.txt', 'operator work'); self.git('add', 'unrelated.txt')
        first = self.vault.capture_memory(content='Alpha excluded original.', purpose='record')
        evidence = first['capture_evidence']; original = (self.root/evidence['path']).read_bytes()
        self.assertFalse(evidence['commit']['committed'])
        self.assertIn('ignored', evidence['commit']['reason'])
        self.assertNotIn(evidence['path'], self.git('ls-tree', '-r', '--name-only', 'HEAD'))
        again = self.vault.capture_memory(content='Alpha excluded original.', purpose='record')
        self.assertEqual(evidence['path'], again['capture_evidence']['path'])
        self.assertEqual(original, (self.root/evidence['path']).read_bytes())
        self.assertEqual(evidence['content_sha256'], again['capture_evidence']['content_sha256'])
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'unrelated.txt')

    def test_gitignored_original_records_without_drafting_dependency(self):
        self.write('.gitignore','raw/sources/**\n')
        with patch.object(Vault,'_draft_memory_with_retry',side_effect=RuntimeError('provider down')) as draft:
            result=self.vault.capture_memory(content='Alpha retained during outage.',purpose='record')
        self.assertEqual(result['recording']['status'],'complete')
        self.assertTrue((self.root/result['capture_evidence']['path']).exists())
        self.assertFalse(result['capture_evidence']['verified'])
        draft.assert_not_called()

    def test_ignored_source_tampering_still_blocks_reuse(self):
        self.write('.gitignore', 'raw/sources/**\n')
        result = self.vault.capture_memory(content='Alpha excluded original.', purpose='record')
        path = self.root/result['capture_evidence']['path']
        path.write_text(path.read_text().replace('Alpha excluded', 'Altered excluded'))
        with self.assertRaisesRegex(ValueError, 'existing capture evidence changed'):
            self.vault.capture_memory(content='Alpha excluded original.', purpose='record')

    def test_ignore_rule_does_not_disable_previously_tracked_source_guard(self):
        result = self.vault.capture_memory(content='Alpha tracked original.', purpose='record')
        self.write('.gitignore', 'raw/sources/**\n')
        path = self.root/result['capture_evidence']['path']
        path.write_text(path.read_text().replace('Alpha tracked', 'Altered tracked'))
        with self.assertRaisesRegex(ValueError, 'committed capture evidence changed'):
            self.vault.capture_memory(content='Alpha tracked original.', purpose='record')

    def test_unknown_git_ignore_policy_blocks_drafting(self):
        with patch('second_brain_mcp.capture_evidence._ignored_by_git',
                   side_effect=RuntimeError('cannot determine capture source Git policy')), \
             patch.object(Vault, '_draft_memory_with_retry') as draft:
            with self.assertRaisesRegex(RuntimeError, 'Git policy'):
                self.vault.capture_memory(content='Alpha unknown policy.', purpose='record')
        draft.assert_not_called()
        self.assertFalse(list((self.root/'raw').rglob('capture-*.md')))

    def test_symlinked_raw_directory_cannot_escape_vault(self):
        outside = self.root.parent/'outside-capture'
        outside.mkdir(exist_ok=True);self.addCleanup(lambda:outside.rmdir())
        (self.root/'raw').mkdir();(self.root/'raw/sources').symlink_to(outside,target_is_directory=True)
        with self.assertRaisesRegex(ValueError,'unsafe capture evidence path'):
            self.vault.capture_memory(content='Alpha original source.', purpose='record')
        self.assertFalse(list(outside.iterdir()))
