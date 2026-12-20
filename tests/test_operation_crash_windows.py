"""Restart a fresh process after each previously uncovered journal boundary."""
import errno
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from second_brain_mcp import memory_operation_journal as journal
from second_brain_mcp import memory_operations as operations
from second_brain_mcp.vault_updates import read_wiki_source_generation


def stop_writer(root, point):
    def stop(*args):
        os._exit(71)

    def interrupt_history(path, data, *args, **kwargs):
        if point == 'legacy_blob' or path.name == 'manifest.json':
            with path.open('xb') as stream:
                stream.write(data[:2])
                stream.flush()
                os.fsync(stream.fileno())
            stop()
        write_immutable(path, data, *args, **kwargs)

    write_immutable = journal._write_immutable
    if point.startswith('legacy_'):
        cut = patch.object(journal, '_write_immutable', interrupt_history)
    elif point == 'before_history_fsync':
        fsync = os.fsync
        def stop_at_file(fd):
            path = Path(os.readlink(f'/proc/self/fd/{fd}'))
            if root/journal.HISTORY_REL in path.parents and path.is_file():
                stop()
            fsync(fd)
        cut = patch.object(os, 'fsync', stop_at_file)
    elif point == 'after_ref_update':
        cut = patch.object(operations, '_fault_point', lambda name: stop() if name == point else None)
    else:
        cut = patch.object(operations, point, stop)
    before = (root/'wiki/existing.md').read_bytes()
    with cut:
        operations.apply_operation(root, operation_id='fixture', kind='revise', changes=[
            operations.FileChange('wiki/existing.md', hashlib.sha256(before).hexdigest(), b'Revised.\n'),
            operations.FileChange('wiki/new.md', None, b'Created.\n'),
        ], metadata={})


class OperationCrashWindows(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git('init', '-q')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        (self.root/'wiki').mkdir()
        self.existing = self.root/'wiki/existing.md'
        self.existing.write_bytes(b'Original.\n')
        self.git('add', 'wiki')
        self.git('commit', '-qm', 'seed')
        self.base = self.git('rev-parse', 'HEAD')
        (self.root/'other.txt').write_bytes(b'Independent staged work.\n')
        self.git('add', 'other.txt')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root).decode().strip()

    def interrupt(self, point):
        child = multiprocessing.get_context('spawn').Process(target=stop_writer, args=(self.root, point))
        child.start()
        child.join(timeout=30)
        try:
            self.assertEqual(child.exitcode, 71)
        finally:
            if child.is_alive():
                child.kill()
                child.join()
        self.assertEqual(len(journal.pending_records(self.root)), 1)

    def check_committed(self):
        commit = self.git('rev-parse', 'HEAD')
        result = operations.recover_operations(self.root)
        self.assertEqual([(r['outcome'], r['commit']) for r in result], [('already_applied', commit)])
        self.assertEqual(read_wiki_source_generation(self.root), 1)
        self.assertEqual(self.git('rev-parse', 'HEAD'), commit)
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'other.txt')
        self.assertEqual(self.git('show', ':other.txt'), 'Independent staged work.')
        self.assertEqual(self.existing.read_bytes(), b'Revised.\n')
        self.assertEqual((self.root/'wiki/new.md').read_bytes(), b'Created.\n')
        self.assertEqual(operations.recover_operations(self.root), [])

    def test_exit_after_index_update(self):
        self.interrupt('ensure_wiki_source_generation')
        self.assertEqual(read_wiki_source_generation(self.root), 0)
        self.check_committed()

    def test_exit_after_generation_update(self):
        self.interrupt('remove_pending')
        self.assertEqual(read_wiki_source_generation(self.root), 1)
        self.check_committed()

    def test_mixed_prior_and_committed_index_entries(self):
        self.interrupt('after_ref_update')
        self.git('reset', '-q', 'HEAD', '--', 'wiki/new.md')
        self.check_committed()

    def test_unrelated_descendant_and_unstaged_changes_survive(self):
        self.interrupt('after_ref_update')
        operation_commit = self.git('rev-parse', 'HEAD')
        (self.root/'other.txt').write_bytes(b'Unstaged addition to staged work.\n')
        new_file = self.root/'later.txt'
        new_file.write_bytes(b'Descendant commit.\n')
        self.git('add', 'later.txt')
        self.git('commit', '--only', '-qm', 'independent descendant', '--', 'later.txt')
        head = self.git('rev-parse', 'HEAD')
        new_file.write_bytes(b'Further unstaged edit.\n')
        result = operations.recover_operations(self.root)
        self.assertEqual([(r['outcome'], r['commit']) for r in result], [('already_applied', operation_commit)])
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'other.txt')
        self.assertEqual(self.git('show', ':other.txt'), 'Independent staged work.')
        self.assertEqual((self.root/'other.txt').read_bytes(), b'Unstaged addition to staged work.\n')
        self.assertEqual(new_file.read_bytes(), b'Further unstaged edit.\n')
        self.assertEqual(operations.recover_operations(self.root), [])

    def test_commit_only_on_another_branch_is_not_finalized(self):
        self.interrupt('after_ref_update')
        abandoned = self.git('rev-parse', 'HEAD')
        self.git('branch', 'other-tip', abandoned)
        self.git('update-ref', 'HEAD', self.base, abandoned)
        result = operations.recover_operations(self.root)
        self.assertEqual(result[0]['outcome'], 'conflict')
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
        self.assertEqual(self.git('rev-parse', 'other-tip'), abandoned)
        self.assertEqual(self.existing.read_bytes(), b'Original.\n')
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'other.txt')

    def test_conflicting_staged_bytes_survive_even_with_clean_worktree(self):
        self.interrupt('after_ref_update')
        self.existing.write_bytes(b'Different staged bytes.\n')
        self.git('add', 'wiki/existing.md')
        self.existing.write_bytes(b'Revised.\n')
        before = self.git('ls-files', '--stage')
        with self.assertRaises(operations.OperationRecoveryError):
            operations.recover_operations(self.root)
        self.assertEqual(self.git('ls-files', '--stage'), before)
        self.assertEqual(len(journal.pending_records(self.root)), 1)

    def check_incomplete(self):
        self.assertEqual(operations.recover_operations(self.root)[0]['outcome'], 'conflict')
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
        self.assertEqual(self.existing.read_bytes(), b'Original.\n')
        self.assertFalse((self.root/'wiki/new.md').exists())
        self.assertFalse((self.root/journal.HISTORY_REL/'fixture').exists())
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'other.txt')
        self.assertEqual(read_wiki_source_generation(self.root), 0)
        self.assertEqual(operations.recover_operations(self.root), [])

    def test_exit_before_history_file_fsync_does_not_publish_final_name(self):
        self.interrupt('before_history_fsync')
        history = self.root/journal.HISTORY_REL/'fixture'
        self.assertEqual(list(history.rglob('*.bin')), [])
        self.check_incomplete()

    def test_legacy_incomplete_blob_before_manifest(self):
        self.interrupt('legacy_blob')
        self.check_incomplete()

        archives = list((self.root/journal.PENDING_REL.parent/'interrupted').glob('fixture-*'))
        self.assertEqual(len(archives), 1)
        self.assertEqual((archives[0]/'blobs/0000-after.bin').read_bytes(), b'Re')

    def test_legacy_incomplete_manifest(self):
        self.interrupt('legacy_manifest')
        self.check_incomplete()

    def test_legacy_incomplete_blob_with_changed_worktree(self):
        self.interrupt('legacy_blob')
        self.existing.write_bytes(b'Independent changes.\n')
        with self.assertRaises(operations.OperationRecoveryError):
            operations.recover_operations(self.root)
        self.assertEqual(self.existing.read_bytes(), b'Independent changes.\n')
        self.assertEqual(len(journal.pending_records(self.root)), 1)

    def test_incomplete_history_staged_by_user_is_retained(self):
        self.interrupt('legacy_blob')
        self.git('add', '-f', 'raw/memory-operations/fixture')
        before = self.git('ls-files', '--stage')
        with self.assertRaises(operations.OperationRecoveryError):
            operations.recover_operations(self.root)
        self.assertEqual(self.git('ls-files', '--stage'), before)
        self.assertEqual(len(journal.pending_records(self.root)), 1)

    def test_damaged_manifest_with_advanced_head_requires_manual_resolution(self):
        self.interrupt('legacy_manifest')
        self.git('commit', '--allow-empty', '-qm', 'independent change')
        before = self.git('rev-parse', 'HEAD')
        history = self.root/journal.HISTORY_REL/'fixture/manifest.json'
        damaged = history.read_bytes()
        with self.assertRaises(operations.OperationRecoveryError):
            operations.recover_operations(self.root)
        self.assertEqual(history.read_bytes(), damaged)
        self.assertEqual(self.git('rev-parse', 'HEAD'), before)
        self.assertEqual(len(journal.pending_records(self.root)), 1)

    def test_invalid_pending_digest_retains_incomplete_history(self):
        self.interrupt('legacy_blob')
        pending, = journal.pending_records(self.root)
        record = json.loads(pending.read_text())
        record['manifest_sha256'] = 'invalid'
        pending.write_text(json.dumps(record))
        with self.assertRaises(operations.OperationRecoveryError):
            operations.recover_operations(self.root)
        self.assertTrue((self.root/journal.HISTORY_REL/'fixture/blobs/0000-after.bin').exists())

    def test_cross_device_quarantine_uses_private_raw_directory(self):
        self.interrupt('legacy_blob')
        rename = Path.rename

        def separate_cache_filesystem(source, destination):
            if self.root / journal.PENDING_REL.parent in destination.parents:
                raise OSError(errno.EXDEV, 'cross-device rename')
            return rename(source, destination)

        with patch.object(Path, 'rename', separate_cache_filesystem):
            self.check_incomplete()
        private = self.root/'raw/private/.interrupted-memory-operations'
        self.assertEqual(private.stat().st_mode & 0o777, 0o700)
        archives = list(private.glob('fixture-*'))
        self.assertEqual(len(archives), 1)
        self.assertEqual((archives[0]/'blobs/0000-after.bin').read_bytes(), b'Re')

    def test_incompatible_quarantine_filesystems_preserve_original_and_pending(self):
        self.interrupt('legacy_blob')
        with patch.object(Path, 'rename', side_effect=OSError(errno.EXDEV, 'cross-device rename')):
            with self.assertRaises(operations.OperationRecoveryError):
                operations.recover_operations(self.root)
        self.assertEqual(len(journal.pending_records(self.root)), 1)
        original = self.root/journal.HISTORY_REL/'fixture/blobs/0000-after.bin'
        self.assertEqual(original.read_bytes(), b'Re')
        self.assertFalse(list((self.root/'raw/private/.interrupted-memory-operations').iterdir()))
