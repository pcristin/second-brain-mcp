import json
from pathlib import Path
import subprocess
import tempfile
import unittest


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], stderr=subprocess.PIPE).decode().strip()


class RepositoryBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        for name in ('app', 'vault'):
            root = self.base / name
            root.mkdir()
            git(root, 'init', '-b', 'master')
            git(root, 'config', 'user.email', 'tests@example.invalid')
            git(root, 'config', 'user.name', 'Tests')
            (root / 'tracked.md').write_text(name)
            (root / '.gitignore').write_text('.env*\n')
            git(root, 'add', '.')
            git(root, 'commit', '-m', name)
        self.app, self.vault = self.base/'app', self.base/'vault'
        self.work = self.base/'work'
        self.work.mkdir()

    def test_bundles_restore_independent_histories_and_exclude_untracked_credentials(self):
        from second_brain_mcp.repository_backup import repository_entries
        (self.app/'.env.local').write_text('secret sentinel')
        entries = dict(repository_entries(self.vault, self.app, self.work))
        provenance = json.loads(entries['recovery/repositories.json'].read_text())
        for kind in ('application', 'memories'):
            source = self.app if kind == 'application' else self.vault
            target = self.base / ('restore-'+kind)
            subprocess.run(['git', 'clone', str(entries[f'recovery/{kind}.bundle']), str(target)], check=True, capture_output=True)
            self.assertEqual(git(target, 'rev-parse', 'HEAD'), provenance[kind]['commit'])
            self.assertEqual(git(source, 'rev-parse', 'HEAD'), git(target, 'rev-parse', 'HEAD'))
            self.assertFalse((target/'.env.local').exists())
        (self.vault/'tracked.md').write_text('new memory')
        git(self.vault, 'commit', '-am', 'memory save')
        self.assertEqual(git(self.app, 'rev-parse', 'HEAD'), provenance['application']['commit'])

    def test_dirty_application_is_rejected_before_bundle_creation(self):
        from second_brain_mcp.repository_backup import repository_entries
        (self.app/'tracked.md').write_text('unreleased change')
        with self.assertRaisesRegex(ValueError, 'application.*clean'):
            repository_entries(self.vault, self.app, self.work)
        self.assertFalse((self.work/'application.bundle').exists())

    def test_untracked_application_module_is_rejected(self):
        from second_brain_mcp.repository_backup import repository_entries
        (self.app/'unreleased.py').write_text('VALUE = 1\n')
        with self.assertRaisesRegex(ValueError, 'application.*clean'):
            repository_entries(self.vault, self.app, self.work)

    def test_working_memory_is_separate_from_committed_history(self):
        from second_brain_mcp.repository_backup import repository_entries
        (self.vault/'tracked.md').write_text('current snapshot data')
        entries = dict(repository_entries(self.vault, self.app, self.work))
        provenance = json.loads(entries['recovery/repositories.json'].read_text())
        self.assertTrue(provenance['memories']['working_tree_changes'])
        self.assertEqual((self.vault/'tracked.md').read_text(), 'current snapshot data')

    def test_encrypted_split_backup_restores_code_history_and_memory_snapshot(self):
        from second_brain_mcp.private_backup import create_key, create_private_backup, restore_private_backup
        (self.vault/'wiki').mkdir()
        (self.vault/'wiki/current.md').write_text('Current owner memory')
        key = self.base/'backup.key'
        create_key(key)
        receipt = create_private_backup(self.vault, self.base/'encrypted', key, application_root=self.app)
        from second_brain_mcp.backup_export import export_private_backup
        exported = export_private_backup(self.base/'encrypted', self.base/'export')
        self.assertEqual(exported['sha256'], receipt['sha256'])
        restored = self.base/'restored'
        restore_private_backup(self.base/'encrypted'/receipt['archive'], restored, key)
        self.assertEqual((restored/'wiki/current.md').read_text(), 'Current owner memory')
        subprocess.run(['git', 'clone', str(restored/'recovery/application.bundle'), str(self.base/'recovered-app')], check=True, capture_output=True)
        self.assertEqual((self.base/'recovered-app/tracked.md').read_text(), 'app')
