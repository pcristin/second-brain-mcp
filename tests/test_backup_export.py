import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


class BackupExportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / 'backups'
        self.source.mkdir()
        self.destination = self.root / 'export'
        self.archive = self.source / 'second-brain-private-20261018T010203Z-1234abcd.tar.gz.gpg'
        self.ciphertext = b'fixture ciphertext\x00' * 100000
        self.archive.write_bytes(self.ciphertext)
        self.receipt = {'archive': self.archive.name,
                        'sha256': hashlib.sha256(self.ciphertext).hexdigest(),
                        'verified': True, 'encrypted': True, 'files': 2,
                        'raw_files': 1, 'triage_state': True,
                        'created_at': '2026-10-18T01:02:03+00:00'}
        self.write_receipt()

    def write_receipt(self):
        (self.source / 'latest-verified.json').write_text(json.dumps(self.receipt))

    def export(self):
        from second_brain_mcp.backup_export import export_private_backup
        return export_private_backup(self.source, self.destination)

    def assert_no_export(self):
        self.assertFalse(self.destination.exists())
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['backups'])

    def test_exports_only_ciphertext_and_receipt_without_key_or_retention_changes(self):
        (self.source / 'owner.key').write_text('do not copy key')
        (self.source / '.env').write_text('do not copy environment')
        result = self.export()
        self.assertEqual(result['status'], 'exported_verified_ciphertext')
        self.assertEqual(sorted(p.name for p in self.destination.iterdir()),
                         sorted([self.archive.name, 'latest-verified.json']))
        self.assertEqual((self.destination / self.archive.name).read_bytes(), self.ciphertext)
        self.assertEqual(json.loads((self.destination / 'latest-verified.json').read_text()), self.receipt)
        self.assertEqual(self.destination.stat().st_mode & 0o777, 0o700)
        for path in self.destination.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertTrue((self.source / 'owner.key').exists())
        self.assertEqual(self.archive.read_bytes(), self.ciphertext)

    def test_rejects_tampered_ciphertext_and_cleans_staging(self):
        self.archive.write_bytes(b'tampered ciphertext')
        with self.assertRaises(ValueError):
            self.export()
        self.assert_no_export()

    def test_rejects_malformed_or_secret_bearing_receipts(self):
        cases = [('archive', '../owner.key'), ('archive', '/tmp/owner.key'),
                 ('archive', 'owner.key'), ('verified', 'true'), ('encrypted', 1),
                 ('sha256', 'x' * 64), ('files', True), ('raw_files', -1),
                 ('created_at', 'yesterday'), ('key', 'private key sentinel')]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                saved = self.receipt.copy()
                self.receipt[field] = value
                self.write_receipt()
                with self.assertRaises(ValueError):
                    self.export()
                self.assert_no_export()
                self.receipt = saved

    def test_rejects_invalid_json_duplicate_keys_and_missing_receipt_fields(self):
        for raw in ['[]', '{', '{}', json.dumps(self.receipt)[:-1] + ', "verified": false}']:
            (self.source / 'latest-verified.json').write_text(raw)
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.export()
            self.assert_no_export()

    def test_rejects_symlinked_archive_receipt_and_source_directory(self):
        for name in [self.archive.name, 'latest-verified.json']:
            path = self.source / name
            original = self.source / ('real-' + name)
            path.rename(original)
            path.symlink_to(original)
            with self.subTest(name=name), self.assertRaises((ValueError, OSError)):
                self.export()
            self.assert_no_export()
            path.unlink()
            original.rename(path)
        alias = self.root / 'alias'
        alias.symlink_to(self.source, target_is_directory=True)
        self.source = alias
        with self.assertRaises((ValueError, OSError)):
            self.export()
        self.assertFalse(self.destination.exists())

    def test_refuses_existing_destination_without_modifying_it(self):
        self.destination.mkdir()
        marker = self.destination / 'keep'
        marker.write_text('untouched')
        with self.assertRaises((ValueError, OSError)):
            self.export()
        self.assertEqual(marker.read_text(), 'untouched')

    def test_copy_failure_cleans_staging(self):
        from second_brain_mcp import backup_export
        with patch.object(backup_export, '_copy_ciphertext', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.export()
        self.assert_no_export()

    def test_detects_corrupt_destination_before_publication(self):
        from second_brain_mcp import backup_export
        copy = backup_export._copy_ciphertext

        def corrupt(source, destination):
            result = copy(source, destination)
            destination.seek(0)
            destination.write(b'corruption')
            destination.flush()
            return result

        with patch.object(backup_export, '_copy_ciphertext', side_effect=corrupt):
            with self.assertRaises(ValueError):
                self.export()
        self.assert_no_export()

    def test_detects_receipt_change_during_copy(self):
        from second_brain_mcp import backup_export
        copy = backup_export._copy_ciphertext

        def change_receipt(source, destination):
            result = copy(source, destination)
            self.receipt['verified'] = False
            self.write_receipt()
            return result

        with patch.object(backup_export, '_copy_ciphertext', side_effect=change_receipt):
            with self.assertRaises(ValueError):
                self.export()
        self.assert_no_export()

    def test_detects_source_replacement_during_copy(self):
        from second_brain_mcp import backup_export
        copy = backup_export._copy_ciphertext

        def replace_source(source, destination):
            result = copy(source, destination)
            self.archive.unlink()
            self.archive.write_bytes(self.ciphertext)
            return result

        with patch.object(backup_export, '_copy_ciphertext', side_effect=replace_source):
            with self.assertRaises(ValueError):
                self.export()
        self.assert_no_export()

    def test_rejects_symlinked_destination_parent(self):
        alias = self.root / 'alias'
        alias.symlink_to(self.root, target_is_directory=True)
        self.destination = alias / 'export'
        with self.assertRaises((ValueError, OSError)):
            self.export()
        self.assertFalse(self.destination.exists())

    def test_destination_created_during_export_is_not_overwritten(self):
        from second_brain_mcp import backup_export
        copy = backup_export._copy_ciphertext

        def create_target(source, destination):
            result = copy(source, destination)
            self.destination.mkdir()
            return result

        with patch.object(backup_export, '_copy_ciphertext', side_effect=create_target):
            with self.assertRaises((ValueError, OSError)):
                self.export()
        self.assertEqual(list(self.destination.iterdir()), [])
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['backups', 'export'])

    def test_cli_reports_local_export_and_rejects_second_export(self):
        script = Path(__file__).resolve().parents[1] / 'scripts/export_private_backup.py'
        command = [sys.executable, '-B', str(script), '--source-dir', str(self.source),
                   '--destination', str(self.destination)]
        result = subprocess.run(command, capture_output=True, text=True,
                                env={'PATH': os.environ.get('PATH', '/usr/bin:/bin')})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'exported_verified_ciphertext')
        second = subprocess.run(command, capture_output=True, text=True,
                                env={'PATH': '/usr/bin:/bin'})
        self.assertNotEqual(second.returncode, 0)


if __name__ == '__main__':
    unittest.main()
