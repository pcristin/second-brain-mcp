import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import getpass
from scripts import setup_s3_backup as setup
from scripts.setup_s3_backup import save_credentials, verify_recovery_key


class BackupSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_terminal_echo_failure_never_reads_or_saves_secrets(self):
        for action in ('credentials', 'verify-key'):
            with self.subTest(action=action), \
                 patch('sys.argv', ['setup', action, '--directory', str(self.root)]), \
                 patch('sys.stdin.isatty', return_value=True), \
                 patch('sys.stdout.isatty', return_value=True), \
                 patch('getpass.getpass', side_effect=getpass.fallback_getpass), \
                 patch('getpass._raw_input', return_value='synthetic-secret') as read_secret, \
                 self.assertRaises(SystemExit) as result:
                setup.main()
            self.assertEqual(result.exception.code, 1)
            read_secret.assert_not_called()
            self.assertFalse((self.root / 's3-credentials.json').exists())

    def test_credentials_are_private_and_not_overwritten(self):
        path = self.root / 'credentials.json'
        save_credentials(path, 'test-access', 'test-secret')
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(path.read_text()), {
            'access_key_id': 'test-access', 'secret_access_key': 'test-secret'})
        with self.assertRaises(FileExistsError):
            save_credentials(path, 'replacement', 'replacement')
        self.assertEqual(json.loads(path.read_text())['access_key_id'], 'test-access')

    def test_rejects_symlink_destination_without_touching_target(self):
        target = self.root / 'target'
        target.write_text('unchanged')
        link = self.root / 'credentials.json'
        link.symlink_to(target)
        with self.assertRaises(OSError):
            save_credentials(link, 'test-access', 'test-secret')
        self.assertEqual(target.read_text(), 'unchanged')

    def test_rejects_shared_directory(self):
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            save_credentials(self.root / 'credentials.json', 'test-access', 'test-secret')

    def test_rejects_malformed_credentials_without_creating_file(self):
        for key, secret in [('', 'valid'), ('valid', ''), ('bad\nkey', 'valid'), ('valid', 'bad secret')]:
            with self.subTest(key=key, secret=secret), self.assertRaises(ValueError):
                save_credentials(self.root / 'credentials.json', key, secret)
        self.assertFalse((self.root / 'credentials.json').exists())

    def test_copy_check_matches_existing_key_without_changing_it(self):
        key = self.root / 'backup.key'
        original = b'a' * 64 + b'\n'
        key.write_bytes(original)
        key.chmod(0o600)
        self.assertTrue(verify_recovery_key(key, 'a' * 64))
        self.assertFalse(verify_recovery_key(key, 'b' * 64))
        self.assertEqual(key.read_bytes(), original)

    def test_copy_check_rejects_symlink_and_readable_key(self):
        key = self.root / 'backup.key'
        key.write_text('a' * 64)
        key.chmod(0o644)
        with self.assertRaises(ValueError):
            verify_recovery_key(key, 'a' * 64)
        key.chmod(0o600)
        link = self.root / 'link'
        link.symlink_to(key)
        with self.assertRaises(OSError):
            verify_recovery_key(link, 'a' * 64)
