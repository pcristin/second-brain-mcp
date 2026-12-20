"""Scoped recovery regressions for the final catalog re-review."""
from contextlib import redirect_stdout
from io import StringIO
import json
import sqlite3
import subprocess
import unittest

from second_brain_mcp.catalog_cli import main
from second_brain_mcp.catalog_normalization import plan_wiki_normalization,apply_wiki_normalization,seal
from second_brain_mcp.catalog_capture_normalization import plan_capture_normalization,undo_capture_normalization
from second_brain_mcp.memory_taxonomy import TAXONOMY_VERSION


class RecoveryResidualTests(unittest.TestCase):
    def setUp(self):
        from test_catalog_capture_normalization import CaptureNormalizationTests
        self.capture=CaptureNormalizationTests();self.capture.setUp();self.addCleanup(self.capture.doCleanups)
        self.root=self.capture.root;(self.root/'wiki').mkdir();self.page=self.root/'wiki/page.md'
        self.before=b'---\ntitle: Deployment\ntags_json: ["software-deployment"]\n---\nBody'
        self.page.write_bytes(self.before)
        for args in [('init','-q'),('config','user.name','Test'),('config','user.email','test@example.invalid'),('add','wiki'),('commit','-qm','seed')]:
            subprocess.run(['git',*args],cwd=self.root,check=True,capture_output=True)
        wiki=plan_wiki_normalization(self.root)
        self.manifest=seal({'kind':'catalog-legacy-normalization','root':str(self.root),'version':wiki['version'],
            'catalog_sha256':wiki['catalog_sha256'],'wiki':wiki,'captures':plan_capture_normalization(self.root)})
        self.plan=self.root/'plan.json';self.plan.write_text(json.dumps(self.manifest))
        self.backup=self.root/'backup.sqlite3';self.backup_receipt=self.root/'backup.sqlite3.catalog-backup.json'

    def apply(self,backup=None,output=None):
        with redirect_stdout(StringIO()):
            main(['apply','--manifest',str(self.plan),'--backup',str(backup or self.backup),
                  '--output',str(output or self.root/'apply.json')])

    def undo(self):
        with redirect_stdout(StringIO()):main(['undo','--manifest',str(self.plan),'--output',str(self.root/'undo.json')])

    def change_unowned_capture_state(self):
        with sqlite3.connect(self.capture.database) as db:
            db.execute("UPDATE capture_taxonomy SET scope='independent edit' WHERE version!=?",(TAXONOMY_VERSION,))
            db.execute('''INSERT INTO capture_taxonomy(path,content_sha256,payload_sha256,version,model,state,metadata)
              SELECT path,content_sha256,payload_sha256,?,model,state,metadata FROM capture_taxonomy WHERE version!=?''',
              (TAXONOMY_VERSION,TAXONOMY_VERSION))
        return self.capture.rows()

    def test_wiki_only_partial_rollback_ignores_unowned_changed_capture_state(self):
        apply_wiki_normalization(self.root,self.manifest['wiki'])
        capture_rows=self.change_unowned_capture_state()
        self.undo()
        self.assertEqual(self.page.read_bytes(),self.before);self.assertEqual(self.capture.rows(),capture_rows)

    def test_already_undone_capture_projection_does_not_block_remaining_wiki_undo(self):
        self.apply();undo_capture_normalization(self.root,self.manifest['captures'])
        capture_rows=self.change_unowned_capture_state()
        self.undo()
        self.assertEqual(self.page.read_bytes(),self.before);self.assertEqual(self.capture.rows(),capture_rows)

    def assert_replay_cannot_overwrite_original(self,target):
        self.apply();before_backup=self.backup.read_bytes();before_receipt=self.backup_receipt.read_bytes()
        with self.assertRaises(ValueError):self.apply(self.root/'different-backup.sqlite3',target)
        self.assertEqual(self.backup.read_bytes(),before_backup)
        self.assertEqual(self.backup_receipt.read_bytes(),before_receipt)
        self.assertFalse((self.root/'different-backup.sqlite3').exists())
        # The original invocation still replays successfully after rejection.
        self.apply(output=self.root/'replay.json')

    def test_replay_cannot_overwrite_original_receipted_sqlite_backup(self):
        self.assert_replay_cannot_overwrite_original(self.backup)

    def test_replay_cannot_overwrite_original_backup_digest_sidecar(self):
        self.assert_replay_cannot_overwrite_original(self.backup_receipt)

    def test_overlapped_apply_rechecks_original_backup_before_second_mutation(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from second_brain_mcp.vault import Vault
        from second_brain_mcp import catalog_cli
        original_lock=Vault._canonical_mutation_lock;original_apply=catalog_cli.apply_wiki_normalization
        interleaved=False;snapshot={};wiki_calls=[]
        @contextmanager
        def overlap(vault):
            nonlocal interleaved
            if not interleaved:
                interleaved=True
                # Invocation A finishes after B's early guard but before B's lock.
                self.apply()
                snapshot.update(backup=self.backup.read_bytes(),receipt=self.backup_receipt.read_bytes(),
                                page=self.page.read_bytes(),rows=self.capture.rows())
            with original_lock(vault):yield
        def track_wiki(*args,**kwargs):
            wiki_calls.append(1);return original_apply(*args,**kwargs)
        with patch.object(Vault,'_canonical_mutation_lock',overlap),patch.object(catalog_cli,'apply_wiki_normalization',side_effect=track_wiki):
            with self.assertRaises(ValueError):self.apply(self.root/'alternate.sqlite3',self.backup)
        self.assertTrue(interleaved);self.assertEqual(len(wiki_calls),1)
        self.assertTrue(self.backup.read_bytes().startswith(b'SQLite format 3\x00'))
        self.assertEqual(self.backup.read_bytes(),snapshot['backup'])
        self.assertEqual(self.backup_receipt.read_bytes(),snapshot['receipt'])
        self.assertEqual(self.page.read_bytes(),snapshot['page']);self.assertEqual(self.capture.rows(),snapshot['rows'])
        self.assertFalse((self.root/'alternate.sqlite3').exists())
