import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts.recovery_drill import hidden, run_drill
from second_brain_mcp.backup_s3 import _keys
from second_brain_mcp.private_backup import create_key, create_private_backup


class ReadOnlyS3:
    def __init__(self, objects):
        self.objects = objects
        self.calls = []

    def get_object(self, *, Bucket, Key):
        self.calls.append((Bucket, Key))
        raw = self.objects[Key]
        return {'Body': io.BytesIO(raw), 'ContentLength': len(raw)}


@unittest.skipUnless(shutil.which('gpg') and shutil.which('git'), 'requires GPG and Git')
class RecoveryDrillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        patcher = patch.dict("os.environ", {"SECOND_BRAIN_OFFHOST_BACKUP_BUCKET": "example-backup-bucket"})
        patcher.start()
        cls.addClassCleanup(patcher.stop)
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.base = Path(cls.temp.name).resolve()
        for kind in ('application', 'memories'):
            root = cls.base / kind
            root.mkdir()
            subprocess.run(['git', 'init', str(root)], check=True, capture_output=True)
            (root / 'wiki').mkdir()
            (root / 'wiki/fixture.md').write_text('Synthetic recovery evidence ' + kind)
            for args in (('add', '.'), ('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-m', kind)):
                subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True)
        key = create_key(cls.base / 'fixture.key')
        cls.passphrase = key.read_text().strip()
        cls.receipt = create_private_backup(cls.base / 'memories', cls.base / 'encrypted', key,
                                           application_root=cls.base / 'application')
        archive = (cls.base / 'encrypted' / cls.receipt['archive']).read_bytes()
        pointer = {k: cls.receipt[k] for k in ('archive', 'sha256', 'created_at')}
        pointer.update(version=1, bytes=len(archive), previous_archive=None)
        archive_key, receipt_key = _keys('second-brain', cls.receipt['archive'])
        cls.archive_key = archive_key
        cls.objects = {'second-brain/latest.json': json.dumps(pointer).encode(),
                       archive_key: archive, receipt_key: json.dumps(cls.receipt).encode()}

    def test_read_only_remote_restore_clones_both_histories_and_never_saves_key(self):
        target = self.base / 'successful'
        client = ReadOnlyS3(self.objects)
        result = run_drill(client, target, self.passphrase)
        self.assertEqual(result['files'], self.receipt['files'])
        self.assertEqual(set(result['histories']), {'application', 'memories'})
        self.assertFalse(result['independent_machine_verified'])
        self.assertFalse(result['key_retrieval_verified'])
        self.assertEqual(len(client.calls), 3)
        self.assertEqual((target / 'snapshot/wiki/fixture.md').read_text(), 'Synthetic recovery evidence memories')
        for path in target.rglob('*'):
            if path.is_file():
                self.assertNotIn(self.passphrase.encode(), path.read_bytes())
                self.assertEqual(path.stat().st_mode & 0o077, 0)
        self.assertFalse(list(target.glob('.download-*')))
        self.assertFalse((target / '.download').exists())

    def test_corrupt_ciphertext_and_wrong_key_remove_partial_plaintext(self):
        corrupt = dict(self.objects)
        corrupt[self.archive_key] = b'x' + corrupt[self.archive_key][1:]
        for suffix, objects, key in (('corrupt', corrupt, self.passphrase), ('wrongkey', self.objects, 'wrong' * 10)):
            target = self.base / suffix
            with self.assertRaises(ValueError):
                run_drill(ReadOnlyS3(objects), target, key)
            self.assertFalse(target.exists())

    def test_existing_destination_and_symlink_parent_are_never_modified(self):
        target = self.base / 'existing'
        target.mkdir()
        (target / 'sentinel').write_text('keep')
        with self.assertRaises(FileExistsError):
            run_drill(ReadOnlyS3(self.objects), target, self.passphrase)
        self.assertEqual((target / 'sentinel').read_text(), 'keep')
        alias = self.base / 'alias'
        alias.symlink_to(self.base, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'symlinks'):
            run_drill(ReadOnlyS3(self.objects), alias / 'unsafe', self.passphrase)
        self.assertFalse((self.base / 'unsafe').exists())

    def test_hidden_input_refuses_echo_fallback(self):
        import getpass
        import warnings
        def fallback(_prompt):
            warnings.warn('could echo input', getpass.GetPassWarning)
        with patch('scripts.recovery_drill.getpass.getpass', side_effect=fallback):
            with self.assertRaises(getpass.GetPassWarning):
                hidden('key')

    def test_passphrase_uses_stdin_only(self):
        from second_brain_mcp.private_backup import _gpg
        with patch('second_brain_mcp.private_backup.subprocess.run') as run:
            run.return_value.returncode = 0
            _gpg(self.base / 'cipher', self.base / 'plain', None,
                 decrypt=True, home=self.base / 'gpg-pipe', passphrase=self.passphrase)
        args, kwargs = run.call_args
        self.assertNotIn(self.passphrase, ' '.join(args[0]))
        self.assertNotIn('env', kwargs)
        self.assertEqual(kwargs['input'], (self.passphrase + '\n').encode())


class RecoveryDestinationRaceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()

    def test_mutable_ancestor_rejected_before_download(self):
        writable = self.base / 'shared'
        writable.mkdir(mode=0o777)
        writable.chmod(0o777)
        parent = writable / 'private'
        parent.mkdir(mode=0o700)
        with patch('scripts.recovery_drill.download_generation') as download:
            with self.assertRaisesRegex(ValueError, 'untrusted mutable ancestor'):
                run_drill(None, parent / 'restore', 'fixture' * 8, bucket='example-backup-bucket')
        download.assert_not_called()
        self.assertFalse((parent / 'restore').exists())

    def test_parent_swap_stops_restore_and_cleans_only_pinned_original(self):
        parent = self.base / 'private'
        parent.mkdir(mode=0o700)
        victim = self.base / 'unrelated'
        victim.mkdir(mode=0o700)
        (victim / 'restore').mkdir(mode=0o700)
        sentinel = victim / 'restore/keep.txt'
        sentinel.write_text('unrelated data')
        moved = self.base / 'moved-private'

        def replace_parent(_client, download, *, bucket, prefix):
            self.assertEqual((bucket, prefix), ('example-backup-bucket', 'second-brain'))
            (download.parent / 'private.txt').write_text('private restored content')
            parent.rename(moved)
            parent.symlink_to(victim, target_is_directory=True)
            return download / 'archive.gpg', {}

        with patch('scripts.recovery_drill.download_generation', side_effect=replace_parent), \
             patch('scripts.recovery_drill.restore_private_backup') as restore:
            with self.assertRaisesRegex(ValueError, 'path changed'):
                run_drill(None, parent / 'restore', 'fixture' * 8, bucket='example-backup-bucket')
        restore.assert_not_called()
        self.assertEqual(sentinel.read_text(), 'unrelated data')
        self.assertFalse((moved / 'restore').exists())

    def test_destination_swap_never_deletes_replacement_and_reports_residue(self):
        from scripts.recovery_drill import private_destination, CleanupIncomplete
        target = self.base / 'restore'
        moved = self.base / 'moved-restore'
        with self.assertRaises(CleanupIncomplete):
            with private_destination(target):
                (target / 'private.txt').write_text('private content')
                target.rename(moved)
                target.mkdir(mode=0o700)
                (target / 'keep.txt').write_text('replacement')
                raise ValueError('simulated failure')
        self.assertEqual((target / 'keep.txt').read_text(), 'replacement')
        self.assertEqual((moved / 'private.txt').read_text(), 'private content')

    def test_failed_cleanup_message_does_not_claim_removal(self):
        from scripts.recovery_drill import main, CleanupIncomplete
        with patch('sys.argv', ['recovery_drill', '--destination', str(self.base/'restore')]), \
             patch('scripts.recovery_drill.sys.stdin.isatty', return_value=True), \
             patch('scripts.recovery_drill.shutil.which', return_value='/fixture/tool'), \
             patch('scripts.recovery_drill.hidden', return_value='hidden-fixture'), \
             patch('scripts.recovery_drill.client_from_secrets'), \
             patch('scripts.recovery_drill.run_drill', side_effect=CleanupIncomplete()), \
             patch('sys.stderr', new_callable=io.StringIO) as output:
            self.assertEqual(main(), 1)
        self.assertIn('cleanup could not be verified', output.getvalue())
        self.assertNotIn('has been removed', output.getvalue())
