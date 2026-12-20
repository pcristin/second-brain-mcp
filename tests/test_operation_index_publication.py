"""Native Git path staging, its compare-and-swap race, and interrupted publication."""
import hashlib
import multiprocessing
import os
from pathlib import Path
from unittest.mock import patch

from second_brain_mcp import memory_operations, operation_index
from second_brain_mcp.memory_operation_git import _git
from second_brain_mcp.memory_operations import FileChange
from triage_test_support import GitVaultTestCase


def revise(root):
    page = root / 'wiki/log.md'
    before = page.read_bytes()
    change = FileChange('wiki/log.md', hashlib.sha256(before).hexdigest(), before + b'Updated.\n')
    with patch.object(operation_index, 'MIN_INDEX_BYTES', 0):
        return memory_operations.apply_operation(root, kind='triage', operation_id='fixture-change',
                                                 changes=[change], metadata={})


def crash_after_index_lock(root):
    def crash(point):
        if point == 'after_git_index_lock':
            os._exit(74)
    with patch.object(memory_operations, '_fault_point', crash):
        revise(root)


class IndexPublicationTests(GitVaultTestCase):
    def test_triage_keeps_other_staging_and_unstaged_work(self):
        self.write('unrelated.txt', 'user staging')
        self.git('add', 'unrelated.txt')
        self.write('unrelated.txt', 'unstaged followup')
        with patch.object(operation_index, 'advance_selected', wraps=operation_index.advance_selected) as apply:
            result = revise(self.root)
        self.assertEqual(apply.call_count, 1)
        self.assertEqual(result['outcome'], 'applied')
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'unrelated.txt')
        self.assertEqual(self.git('show', ':unrelated.txt'), 'user staging')
        self.assertEqual(self.git('diff', '--name-only'), 'unrelated.txt')

    def test_raced_stage_falls_back_to_native_merge(self):
        advanced = []
        def stage_before_lock(src, dst, **kwargs):
            if Path(dst) == self.root/'.git/index.lock':
                self.write('user-work.txt', 'concurrent staging')
                self.git('add', 'user-work.txt')
                advanced.append(True)
            return original_link(src, dst, **kwargs)
        original_link = os.link
        with patch.object(os, 'link', stage_before_lock):
            self.assertEqual(revise(self.root)['outcome'], 'applied')
        self.assertTrue(advanced)
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'user-work.txt')
        self.assertEqual(self.git('diff', '--name-only'), '')

    def test_concurrent_staging_of_changed_path_remains_a_conflict(self):
        original_link = os.link
        def stage_before_lock(src, dst, **kwargs):
            if Path(dst) == self.root/'.git/index.lock':
                oid = self.git('rev-parse', 'HEAD:wiki/index.md')
                self.git('update-index', '--cacheinfo', '100644', oid, 'wiki/log.md')
            return original_link(src, dst, **kwargs)
        with patch.object(os, 'link', stage_before_lock):
            with self.assertRaisesRegex(memory_operations.OperationRecoveryError, 'staged'):
                revise(self.root)
        self.assertEqual(self.git('show', ':wiki/log.md'), '# Wiki Index')
        self.assertFalse((self.root/'.git/index.lock').exists())

    def test_crash_preserves_owned_lock_identity_for_recovery(self):
        self.write('unrelated.txt', 'retain')
        self.git('add', 'unrelated.txt')
        process = multiprocessing.get_context('spawn').Process(target=crash_after_index_lock, args=(self.root,))
        process.start()
        process.join(10)
        if process.is_alive():
            process.kill()
            process.join()
            self.fail('did not reach the boundary')
        self.assertEqual(process.exitcode, 74)
        self.assertTrue((self.root/'.git/index.lock').exists())
        self.assertEqual(memory_operations.recover_operations(self.root)[0]['outcome'], 'already_applied')
        self.assertFalse((self.root/'.git/index.lock').exists())
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'unrelated.txt')
        self.assertEqual(self.git('diff', '--name-only'), '')

    def test_staged_file_at_added_directory_is_preserved(self):
        base = self.git('rev-parse', 'HEAD')
        self.write('new/child', 'published')
        self.git('add', 'new/child')
        self.git('commit', '-qm', 'publish child')
        commit = self.git('rev-parse', 'HEAD')
        self.git('read-tree', base)
        oid = self.git('rev-parse', base+':wiki/log.md')
        self.git('update-index', '--add', '--cacheinfo', '100644', oid, 'new')
        (self.root/'.second-brain-cache/memory-operations').mkdir(parents=True, exist_ok=True)
        with patch.object(operation_index, 'MIN_INDEX_BYTES', 0):
            self.assertFalse(operation_index.advance_selected(self.root, base, commit, ['new/child'], _git))
        self.assertEqual(self.git('ls-files', '-s', '--', 'new'), '100644 '+oid+' 0\tnew')

    def test_foreign_index_lock_is_never_removed(self):
        lock = self.root/'.git/index.lock'
        lock.write_bytes(b'some other writer')
        operation_index.discard_interrupted_index(self.root, self.git('rev-parse', 'HEAD'))
        self.assertEqual(lock.read_bytes(), b'some other writer')
