"""Ignored originals and durable discovery survive both supported backup paths."""
from pathlib import Path
import tempfile
from triage_test_support import GitVaultTestCase
from second_brain_mcp.vault import Vault
from second_brain_mcp.private_backup import create_key, create_private_backup, restore_private_backup
from scripts.backup_second_brain import create_backup, restore_backup


class AttributedBackupTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.write('.gitignore', 'raw/sources/\n.second-brain-state/\n')
        self.git('add', '.gitignore')
        self.git('commit', '-qm', 'production raw ignore policy')
        self.result = self.vault.capture_memory(content='My chosen telescope is the amberglass model.', purpose='record')

    def assert_discoverable(self, root):
        r = Vault(root).recall_context('amberglass', include_semantic=False)
        self.assertEqual(len(r['attributed_context']), 1, r['attributed_context_status'])
        self.assertEqual(r['attributed_context'][0]['content_sha256'], self.result['capture_evidence']['content_sha256'])

    def test_standard_backup_retains_registry_and_exact_ignored_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            generation = self.vault.mutations.read_generation()
            archive = create_backup(self.root, Path(tmp) / 'archives', service_unit=None)
            self.assertEqual(self.vault.mutations.read_generation(), generation)
            restored = Path(tmp) / 'restored'
            restore_backup(archive, restored)
            self.assert_discoverable(restored)
            self.assertEqual((restored/'.second-brain-state/attributed-captures.sqlite3').stat().st_mode & 0o777,0o600)
            self.assertEqual((restored/self.result['capture_evidence']['path']).stat().st_mode & 0o777,0o600)

    def test_encrypted_backup_retains_registry_and_exact_ignored_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = create_key(Path(tmp) / 'key')
            output = Path(tmp) / 'archives'
            receipt = create_private_backup(self.root, output, key)
            restored = Path(tmp) / 'restored'
            restore_private_backup(output / receipt['archive'], restored, key)
            self.assert_discoverable(restored)

    def test_standard_backup_rejects_changed_registered_source(self):
        source=self.root/self.result['capture_evidence']['path']
        source.write_bytes(source.read_bytes()+b'changed')
        with tempfile.TemporaryDirectory() as tmp:
            output=Path(tmp)/'archives'
            with self.assertRaises(ValueError):
                create_backup(self.root,output,service_unit=None)
            self.assertEqual(list(output.glob('*.tar.gz')),[])

    def test_standard_backup_rejects_missing_registered_source(self):
        (self.root/self.result['capture_evidence']['path']).unlink()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                create_backup(self.root,Path(tmp)/'archives',service_unit=None)
