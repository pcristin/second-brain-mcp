"""Repeated writes, durable interruption and independent action obligations."""
import os
import subprocess
import sys
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from second_brain_mcp.vault import Vault
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_store import TriageStore


class AttributedWorkloadTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.write('.gitignore', 'raw/sources/\n.second-brain-state/\n.second-brain-cache/\n')
        self.git('add', '.gitignore'); self.git('commit', '-qm', 'production ignore policy')
        self.vault = Vault(self.root, write_enabled=True, triage_config=TriageConfig(enabled=True))

    def test_one_hundred_records_and_retries_create_no_review_work(self):
        for index in range(100):
            args = dict(content=f'Workload{index:03d} reports an uncertain count; decision remains open.', purpose='record')
            result = self.vault.capture_memory(**args)
            if index % 10 == 0:
                retry = Vault(self.root, write_enabled=True).capture_memory(**args)
                self.assertEqual(result['path'], retry['path'])
        store = TriageStore(self.root)
        self.assertEqual(store.jobs(), [])
        self.assertEqual(store.status()['pending_verification'], 0)
        self.assertFalse((self.root/'reviews/inbox.md').exists())
        result = Vault(self.root).recall_context('Workload099', include_semantic=False, refresh_index=False)
        self.assertEqual(len(result['attributed_context']), 1)
        self.assertFalse(result['attributed_context'][0]['verified'])
        requested = self.vault.capture_memory(content='Workload review explicitly requested.', purpose='request_review')
        self.assertEqual(requested['requested_action']['status'], 'pending')
        self.assertEqual((self.root/'reviews/inbox.md').read_text().count('- Review ID:'), 1)

    def test_registry_failure_after_source_fsync_retries_without_losing_original(self):
        with patch('second_brain_mcp.attributed_capture_store._schema', side_effect=OSError('storage fault')):
            with self.assertRaises(OSError):
                self.vault.capture_memory(content='Ochre durable original.', purpose='record')
        originals = list((self.root/'raw/sources').glob('capture-*.md'))
        self.assertEqual(len(originals), 1)
        before = originals[0].read_bytes()
        result = Vault(self.root, write_enabled=True).capture_memory(content='Ochre durable original.', purpose='record')
        self.assertEqual(result['recording']['status'], 'complete')
        self.assertEqual((self.root/result['path']).read_bytes(), before)
        self.assertEqual(len(list((self.root/'raw/sources').glob('capture-*.md'))), 1)

    def test_process_death_is_recovered_on_next_capture(self):
        program = '''
import os, sys
from second_brain_mcp.vault import Vault
import second_brain_mcp.memory_operations as operations
def die(name):
    if name == sys.argv[2]: os._exit(77)
operations._fault_point = die
Vault(__import__('pathlib').Path(sys.argv[1]), write_enabled=True).capture_memory(content=sys.argv[2], purpose='request_review')
'''
        for point in ['after_replace:reviews/inbox.md', 'after_ref_update']:
            with self.subTest(point=point):
                result = subprocess.run([sys.executable, '-c', program, str(self.root), point],
                                        env={**os.environ, 'PYTHONPATH': str(__import__('pathlib').Path.cwd())})
                self.assertEqual(result.returncode, 77)
                replay = Vault(self.root, write_enabled=True).capture_memory(content=point, purpose='request_review')
                self.assertEqual(replay['requested_action']['status'], 'pending')
                self.assertEqual((self.root/'reviews/inbox.md').read_text().count(replay['requested_action']['review_id']), 1)
