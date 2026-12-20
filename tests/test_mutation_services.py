"""Updates use the real journal and Git engine through explicit context."""
from contextlib import contextmanager
from dataclasses import replace
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


class MutationServicesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.git('init', '-q', '--initial-branch=main')
        self.git('config', 'user.name', 'Test'); self.git('config', 'user.email', 'test@example.invalid')
        self.path = 'wiki/decisions/old.md'
        page = self.root / self.path
        page.parent.mkdir(parents=True)
        self.before = b'---\ntitle: Old\ntype: decision\nscope: atlas\nprivacy: personal\nvalid_from: 2026-01-01\n---\n# Old\nUse amber.\n'
        page.write_bytes(self.before)
        self.git('add', 'wiki'); self.git('commit', '-qm', 'seed')
        self.args = dict(operation_id='update-service-1', previous_paths=[self.path],
                         expected_hashes={self.path: hashlib.sha256(self.before).hexdigest()},
                         title='Current route', content='Use cobalt.', reason='Route changed.',
                         scope='atlas', effective_at='2026-10-19')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root,
                                       stderr=subprocess.PIPE).decode().strip()

    def service(self, *, enabled=True, triage=False):
        from second_brain_mcp.memory_commit import SaveEventContext
        from second_brain_mcp.memory_storage import PathAccess, require_write
        from second_brain_mcp.memory_update_service import MemoryUpdateContext, MemoryUpdateService
        from second_brain_mcp.memory_validation import clean_title, clean_content
        from second_brain_mcp.mutation_coordinator import MutationCoordinator
        from second_brain_mcp.triage_config import TriageConfig
        self.locks = MutationCoordinator(self.root)
        self.refreshes = []
        def after_commit():
            self.assertEqual(getattr(self.locks.local, 'wiki_source_read_depth', 0), 0)
            self.assertFalse(list((self.root / '.second-brain-cache').glob('memory-operations/pending/*')))
            self.refreshes.append(self.git('rev-parse', 'HEAD'))
        context = MemoryUpdateContext(
            root=self.root, require_write=lambda: require_write(enabled),
            read_snapshot=self.locks.read_snapshot, safe_path=PathAccess(self.root).safe_path,
            clean_title=clean_title, clean_content=clean_content,
            clean_metadata=lambda value, field: str(value).strip(),
            after_commit=after_commit, save_events=SaveEventContext(self.root, TriageConfig(enabled=triage)))
        return MemoryUpdateService(context)

    def test_update_replay_and_undo_preserve_history_generation_and_staging(self):
        service = self.service()
        (self.root / 'unrelated').write_text('draft'); self.git('add', 'unrelated')
        result = service.update_memory(**self.args)
        self.assertEqual(result['outcome'], 'applied')
        self.assertIn('Use cobalt.', (self.root / result['path']).read_text())
        self.assertIn('superseded_by:', (self.root / self.path).read_text())
        self.assertEqual(self.locks.read_generation(), 1)
        replay = service.update_memory(**self.args)
        self.assertEqual(replay['outcome'], 'already_applied')
        self.assertEqual(self.locks.read_generation(), 1)
        conflict = service.update_memory(**{**self.args, 'content': 'Use a different route.'})
        self.assertEqual(conflict['outcome'], 'conflict')
        self.assertEqual(len(self.refreshes), 2)
        undo = service.undo_memory_operation(operation_id='update-service-1', undo_id='undo-service-1', reason='Revert.')
        self.assertEqual(undo['outcome'], 'applied')
        self.assertEqual((self.root / self.path).read_bytes(), self.before)
        self.assertIn('status: archived', (self.root / result['path']).read_text())
        self.assertEqual(self.locks.read_generation(), 2)
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'unrelated')

    def test_write_denial_and_stale_hash_leave_bytes_and_head_unchanged(self):
        service = self.service(enabled=False)
        head = self.git('rev-parse', 'HEAD')
        with self.assertRaisesRegex(ValueError, 'write tools are disabled'):
            service.update_memory(**self.args)
        with self.assertRaisesRegex(ValueError, 'write tools are disabled'):
            service.undo_memory_operation(operation_id='update-service-1', undo_id='undo-service-1', reason='Revert.')
        service = self.service()
        with self.assertRaisesRegex(ValueError, 'expected hash mismatch'):
            service.update_memory(**{**self.args, 'expected_hashes': {self.path: '0'*64}})
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual((self.root / self.path).read_bytes(), self.before)
        self.assertEqual(self.refreshes, [])

    def test_writer_between_snapshot_and_commit_is_detected_without_overwrite(self):
        service = self.service()
        @contextmanager
        def snapshot():
            with self.locks.read_snapshot() as generation:
                yield generation
            with self.locks.canonical_mutation():
                (self.root / self.path).write_bytes(self.before + b'Concurrent owner edit.\n')
        service = type(service)(replace(service.context, read_snapshot=snapshot))
        result = service.update_memory(**self.args)
        self.assertEqual(result['outcome'], 'conflict')
        self.assertEqual((self.root / self.path).read_bytes(), self.before + b'Concurrent owner edit.\n')
        self.assertFalse((self.root / result['path']).exists())
        self.assertEqual(self.refreshes, [])

    def test_engine_failure_rolls_back_without_refresh(self):
        service = self.service()
        head = self.git('rev-parse', 'HEAD')
        with patch('second_brain_mcp.memory_operations.commit_exact_paths', side_effect=OSError('failed')):
            result = service.update_memory(**self.args)
        self.assertEqual(result['outcome'], 'conflict')
        self.assertEqual((self.root / self.path).read_bytes(), self.before)
        self.assertFalse((self.root / result['path']).exists())
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.refreshes, [])
        self.assertEqual(service.update_memory(**self.args)['outcome'], 'applied')

    def test_narrow_update_context_still_queues_classification(self):
        from second_brain_mcp.triage_store import TriageStore
        service = self.service(triage=True)
        result = service.update_memory(**self.args)
        self.assertEqual(result['classification']['status'], 'queued')
        self.assertEqual({j['path'] for j in TriageStore(self.root).jobs(['ready'])},
                         {self.path, result['path']})
