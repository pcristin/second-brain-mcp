import tempfile
from pathlib import Path
from triage_test_support import GitVaultTestCase


class PrivateBackupTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        external = tempfile.TemporaryDirectory()
        self.addCleanup(external.cleanup)
        self.external = Path(external.name)

    def test_encrypted_archive_restores_sensitive_raw_and_ledger(self):
        from second_brain_mcp import private_backup as backup
        import sqlite3
        self.write('raw/inbox/private.md','Private archive sentinel')
        self.write('raw/sources/source.md','Full public source')
        self.write('.env.local','DO_NOT_BACK_UP=credential-sentinel')
        self.write('.second-brain-state/triage.sqlite3',b'')
        with sqlite3.connect(self.root/'.second-brain-state/triage.sqlite3') as db:
            db.execute('create table jobs(id text)');db.execute("insert into jobs values('kept')")
        key=self.external/'owner.key';backup.create_key(key)
        out=self.external/'encrypted'
        receipt=backup.create_private_backup(self.root,out,key)
        archive=out/receipt['archive']
        self.assertNotIn(b'Private archive sentinel',archive.read_bytes())
        target=self.external/'restore'
        verified=backup.restore_private_backup(archive,target,key)
        self.assertEqual((target/'raw/inbox/private.md').read_text(),'Private archive sentinel')
        self.assertFalse((target/'.env.local').exists())
        self.assertEqual(verified['files'],receipt['files'])
        with sqlite3.connect(target/'.second-brain-state/triage.sqlite3') as db:
            self.assertEqual(db.execute('select id from jobs').fetchone()[0],'kept')
        self.assertEqual(key.stat().st_mode & 0o777,0o600)

    def test_tampered_archive_does_not_publish_restore(self):
        from second_brain_mcp import private_backup as backup
        key=self.external/'owner.key';backup.create_key(key)
        out=self.external/'encrypted';receipt=backup.create_private_backup(self.root,out,key)
        archive=out/receipt['archive'];raw=bytearray(archive.read_bytes());raw[len(raw)//2]^=1;archive.write_bytes(raw)
        target=self.external/'bad-restore'
        with self.assertRaises(ValueError):backup.restore_private_backup(archive,target,key)
        self.assertFalse(target.exists())

    def test_rejects_broad_key_permissions(self):
        from second_brain_mcp import private_backup as backup
        key=self.external/'owner.key';backup.create_key(key);key.chmod(0o644)
        with self.assertRaisesRegex(ValueError,'permissions'):
            backup.create_private_backup(self.root,self.external/'encrypted',key)

    def test_backup_restores_hardlinked_history_as_complete_regular_files(self):
        import os
        from second_brain_mcp import private_backup as backup
        first=self.write('raw/memory-operations/a/one.bin',b'original immutable bytes')
        second=self.root/'raw/memory-operations/a/two.bin';os.link(first,second)
        key=self.external/'owner.key';backup.create_key(key)
        out=self.external/'encrypted';receipt=backup.create_private_backup(self.root,out,key)
        target=self.external/'restore'
        backup.restore_private_backup(out/receipt['archive'],target,key)
        self.assertEqual((target/first.relative_to(self.root)).read_bytes(),(target/second.relative_to(self.root)).read_bytes())

    def test_health_detects_tampering_and_retention_keeps_pinned_archive(self):
        import hashlib
        import json
        from datetime import datetime,timezone
        from second_brain_mcp.private_backup_health import attach_private_backup
        from second_brain_mcp.private_backup import prune_private_backups
        directory=self.root/'backups-private';directory.mkdir()
        paths=[]
        for day in range(1,5):
            p=directory/f'second-brain-private-2026100{day}T000000Z-12345678.tar.gz.gpg'
            p.write_bytes(b'fixture ciphertext');paths.append(p)
        paths[0].with_suffix('.gpg.pin').touch()
        receipt={'archive':paths[-1].name,'sha256':hashlib.sha256(paths[-1].read_bytes()).hexdigest(),
            'verified':True,'encrypted':True,'created_at':datetime.now(timezone.utc).isoformat()}
        (directory/'latest-verified.json').write_text(json.dumps(receipt))
        self.assertTrue(attach_private_backup(self.root,{'ok':True})['private_backup']['ok'])
        self.assertEqual(prune_private_backups(directory,2),1)
        self.assertTrue(paths[0].exists());self.assertFalse(paths[1].exists())
        paths[-1].write_bytes(b'tampered')
        self.assertFalse(attach_private_backup(self.root,{'ok':True})['ok'])
        with self.assertRaises(ValueError):prune_private_backups(directory,2)

    def test_pending_transaction_blocks_backup_before_encryption(self):
        from second_brain_mcp import private_backup as backup
        from unittest.mock import patch
        key=self.external/'owner.key';backup.create_key(key)
        self.write('.second-brain-cache/memory-operations/pending/interrupted.json','{}')
        with patch.object(backup,'_gpg') as encryption:
            with self.assertRaisesRegex(ValueError,'pending memory operation'):
                backup.create_private_backup(self.root,self.external/'encrypted',key)
            encryption.assert_not_called()

    def test_retention_one_keeps_verified_latest(self):
        import hashlib
        import json
        from second_brain_mcp.private_backup import prune_private_backups
        directory=self.external/'backups';directory.mkdir()
        paths=[]
        for day in range(1,4):
            path=directory/f'second-brain-private-2026100{day}T000000Z-12345678.tar.gz.gpg'
            path.write_bytes(b'fixture ciphertext');paths.append(path)
        (directory/'latest-verified.json').write_text(json.dumps({'archive':paths[-1].name,
            'verified':True,'sha256':hashlib.sha256(paths[-1].read_bytes()).hexdigest()}))
        self.assertEqual(prune_private_backups(directory,1),2)
        self.assertEqual(list(directory.glob('*.gpg')),[paths[-1]])
        self.assertEqual(prune_private_backups(directory,1),0)
        paths[0].write_bytes(b'older recovery point')
        paths[-1].write_bytes(b'tampered')
        with self.assertRaisesRegex(ValueError,'verified latest'):prune_private_backups(directory,1)
        self.assertTrue(paths[0].exists())

    def test_retention_rejects_nonpositive_and_noninteger_counts(self):
        from second_brain_mcp.private_backup import prune_private_backups
        for keep in (0,-1,True,False,1.5):
            with self.subTest(keep=keep),self.assertRaises(ValueError):
                prune_private_backups(self.external,keep)
