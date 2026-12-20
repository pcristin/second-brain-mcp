"""Content, mode, staging, and recovery fences for optimistic standalone saves."""
from contextlib import contextmanager
import os
import subprocess
from unittest.mock import patch

from second_brain_mcp import capture_persistence, memory_operations, operation_index, operation_tree, prepared_capture_git
from second_brain_mcp.memory_operation_git import current_head
from second_brain_mcp.memory_operation_journal import pending_records
from triage_test_support import GitVaultTestCase


class PreparedCaptureTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        guard = patch.object(operation_index, 'MIN_INDEX_BYTES', 0)
        guard.start()
        self.addCleanup(guard.stop)

    @contextmanager
    def after_prepare(self, action):
        original = capture_persistence.prepare_capture
        def prepare(*args):
            candidate = original(*args)
            self.assertIsNotNone(candidate)
            action(candidate)
            return candidate
        with patch.object(capture_persistence, 'prepare_capture', prepare):
            yield

    def save(self):
        return self.vault.save_memory('Git preparation proof', 'Fixture content', page_type='query')

    def test_tree_equals_native_git_and_retains_other_stages(self):
        def stage_before_admission(candidate):
            # Preflight must not install its speculative tree in the repository.
            self.assertNotEqual(subprocess.run(['git', 'cat-file', '-e', candidate.git.root_tree],
                                               cwd=self.root, capture_output=True).returncode, 0)
            self.write('unrelated', 'staged')
            self.git('add', 'unrelated')
            self.write('unrelated', 'edited later')
        with self.after_prepare(stage_before_admission), patch.object(
                prepared_capture_git, 'publish_tree', wraps=prepared_capture_git.publish_tree) as publish:
            result = self.save()
        self.assertTrue(result['commit']['committed'])
        self.assertEqual(publish.call_count, 1)
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'unrelated')
        self.assertEqual(self.git('show', ':unrelated'), 'staged')
        self.assertEqual(self.git('diff', '--name-only'), 'unrelated')
        paths = self.git('diff', '--name-only', 'HEAD^', 'HEAD').splitlines()
        env = {**os.environ, 'GIT_INDEX_FILE': str(self.root / 'native-index')}
        def native(*args):
            return subprocess.check_output(['git', *args], cwd=self.root, env=env).decode().strip()
        native('read-tree', 'HEAD^')
        native('add', '--', *paths)
        self.assertEqual(native('write-tree'), self.git('rev-parse', 'HEAD^{tree}'))

    def test_changed_working_preimage_rebuilt_without_dropping_edits(self):
        with self.after_prepare(lambda _: self.write('wiki/log.md', 'concurrent edit\n')), patch.object(
                prepared_capture_git, 'publish_tree', wraps=prepared_capture_git.publish_tree) as publish:
            self.save()
        publish.assert_not_called()
        self.assertIn('concurrent edit', self.git('show', 'HEAD:wiki/log.md'))

    def test_changed_working_preimage_is_rescreened(self):
        sensitive = 'sk-' + 'A' * 48
        head = current_head(self.root)
        with self.after_prepare(lambda _: self.write('wiki/log.md', sensitive)):
            with self.assertRaisesRegex(ValueError, 'sensitive'):
                self.save()
        self.assertEqual(current_head(self.root), head)
        self.assertEqual(pending_records(self.root), [])
        self.assertFalse((self.root / 'raw/memory-operations').exists())

    def test_branch_advance_rebuilds_candidate(self):
        def advance(_):
            self.write('external', 'committed separately')
            self.git('add', 'external')
            self.git('commit', '-qm', 'concurrent head')
        with self.after_prepare(advance), patch.object(
                prepared_capture_git, 'publish_tree', wraps=prepared_capture_git.publish_tree) as publish:
            self.save()
        publish.assert_not_called()
        self.assertEqual(self.git('show', 'HEAD:external'), 'committed separately')

    def test_attributes_appearing_after_preparation_use_git_stage(self):
        with self.after_prepare(lambda _: self.write('.gitattributes', '*.md ident\n')), patch(
                'second_brain_mcp.operation_tree.replace_tree_paths', wraps=operation_tree.replace_tree_paths) as fallback:
            self.save()
        fallback.assert_called_once()

    def test_staged_canonical_path_after_preparation_refuses_before_publication(self):
        def stage(_):
            self.write('wiki/log.md', 'preserve staged log\n')
            self.git('add', 'wiki/log.md')
        head = current_head(self.root)
        with self.after_prepare(stage):
            with self.assertRaisesRegex(ValueError, 'path_already_staged'):
                self.save()
        self.assertEqual(head, current_head(self.root))
        self.assertEqual(self.git('show', ':wiki/log.md'), 'preserve staged log')

    def test_executable_mode_between_replacement_and_git_staging_uses_native_mode(self):
        def make_executable(point):
            if point == 'after_replace:wiki/log.md':
                (self.root / 'wiki/log.md').chmod(0o700)
        with patch.object(memory_operations, '_fault_point', make_executable):
            self.save()
        self.assertTrue(self.git('ls-tree', 'HEAD', 'wiki/log.md').startswith('100755 '))

    def test_interrupted_prepared_write_recovers_exact_preimages(self):
        class Crash(BaseException):
            pass
        head = current_head(self.root)
        def crash(point):
            if point == 'before_ref_update':
                raise Crash()
        with self.after_prepare(lambda _: None), patch.object(memory_operations, '_fault_point', crash):
            with self.assertRaises(Crash):
                self.save()
        self.assertTrue(pending_records(self.root))
        memory_operations.recover_operations(self.root)
        self.assertFalse(pending_records(self.root))
        self.assertEqual(head, current_head(self.root))
        self.assertEqual(self.git('diff', '--name-only'), '')
