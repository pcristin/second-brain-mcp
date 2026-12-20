"""Sidecar migration retains classifier lineage and immutable writer receipts."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from second_brain_mcp.attributed_capture_store import DB_REL, _schema as record_schema
from second_brain_mcp.capture_taxonomy import _schema
from second_brain_mcp.catalog_actual_evaluation import sha
from second_brain_mcp.memory_taxonomy import TAXONOMY_VERSION


class CaptureNormalizationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.database=self.root/DB_REL; self.database.parent.mkdir()
        self.path='raw/sources/capture-'+('a'*64)+'.md'; source=self.root/self.path; source.parent.mkdir(parents=True)
        source.write_bytes(b'Immutable attributed original.')
        self.digest=sha(source.read_bytes())
        self.meta={'categories':['Технологии'],'tags':['software-deployment','unknown-subject'],
                   '_context':{'scope':'test','first_retained_at':'2026-01-01T00:00:00Z'}}
        with closing(sqlite3.connect(self.database)) as db:
            record_schema(db);_schema(db)
            db.execute('INSERT INTO records VALUES (?,?,?,?,?)',(self.path,self.digest,'payload','Original',1))
            db.execute('INSERT INTO capture_taxonomy(path,content_sha256,payload_sha256,version,model,state,metadata,progress,scope) VALUES (?,?,?,?,?,?,?,?,?)',
                       (self.path,self.digest,'payload','subject-v1','jev-1.14.0','completed',json.dumps(self.meta),'[{"legacy":"result"}]','test'))
            db.commit()
        self.before=(self.root/self.path).read_bytes()

    def plan(self):
        from second_brain_mcp.catalog_capture_normalization import plan_capture_normalization
        return plan_capture_normalization(self.root)

    def rows(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.row_factory=sqlite3.Row
            return [dict(r) for r in db.execute('SELECT * FROM capture_taxonomy ORDER BY version')]

    def test_legacy_projection_backup_replay_and_undo_preserve_original_and_context(self):
        from second_brain_mcp.catalog_capture_normalization import apply_capture_normalization,undo_capture_normalization
        before=self.rows();manifest=self.plan();self.assertEqual(manifest,self.plan())
        receipt=apply_capture_normalization(self.root,manifest,self.root/'backup.sqlite3')
        self.assertEqual(receipt['inserted'],1); self.assertTrue((self.root/'backup.sqlite3').exists())
        rows=self.rows();self.assertIn(before[0],rows)
        current=next(r for r in rows if r['version']==TAXONOMY_VERSION);meta=json.loads(current['metadata'])
        self.assertEqual(meta['tags'],['deployment']);self.assertEqual(meta['_context'],self.meta['_context'])
        self.assertEqual(meta['_normalization']['kind'],'legacy-normalization')
        self.assertEqual(current['progress'],'[]');self.assertEqual(current['model'],'jev-1.14.0')
        self.assertEqual(apply_capture_normalization(self.root,manifest,self.root/'backup.sqlite3')['outcome'],'already_applied')
        undo_capture_normalization(self.root,manifest)
        self.assertEqual(self.rows(),before);self.assertEqual((self.root/self.path).read_bytes(),self.before)

    def test_changed_record_or_source_rejected_before_insert(self):
        from second_brain_mcp.catalog_capture_normalization import apply_capture_normalization
        manifest=self.plan()
        with closing(sqlite3.connect(self.database)) as db:
            db.execute('UPDATE capture_taxonomy SET scope="changed"');db.commit()
        with self.assertRaises(ValueError):apply_capture_normalization(self.root,manifest,self.root/'backup.sqlite3')
        self.assertEqual(len(self.rows()),1)

    def test_changed_postimage_blocks_undo(self):
        from second_brain_mcp.catalog_capture_normalization import apply_capture_normalization,undo_capture_normalization
        manifest=self.plan();apply_capture_normalization(self.root,manifest,self.root/'backup.sqlite3')
        with closing(sqlite3.connect(self.database)) as db:
            db.execute('UPDATE capture_taxonomy SET scope="changed" WHERE version=?',(TAXONOMY_VERSION,));db.commit()
        with self.assertRaises(ValueError):undo_capture_normalization(self.root,manifest)
        self.assertEqual(len(self.rows()),2)

    def test_resume_after_backup_and_transaction_rollback_reuses_bound_backup(self):
        from second_brain_mcp import catalog_capture_normalization as module
        from unittest.mock import patch
        manifest=self.plan();original=module._check;calls=[]
        def fail_second(*args,**kwargs):
            calls.append(1)
            if len(calls)==2:raise RuntimeError('interrupted before insertion')
            return original(*args,**kwargs)
        with patch.object(module,'_check',side_effect=fail_second):
            with self.assertRaises(RuntimeError):module.apply_capture_normalization(self.root,manifest,self.root/'backup.sqlite3')
        self.assertEqual(len(self.rows()),1)
        self.assertEqual(module.apply_capture_normalization(self.root,manifest,self.root/'backup.sqlite3')['inserted'],1)

    def test_undo_before_capture_insert_is_safe_for_partially_applied_combined_manifest(self):
        from second_brain_mcp.catalog_capture_normalization import undo_capture_normalization
        before=self.rows();result=undo_capture_normalization(self.root,self.plan())
        self.assertEqual(result['outcome'],'not_applied');self.assertEqual(self.rows(),before)

    def test_apply_rejects_saved_projection_that_changes_context_or_lineage(self):
        from second_brain_mcp.catalog_capture_normalization import apply_capture_normalization
        from second_brain_mcp.catalog_normalization import seal
        from second_brain_mcp.catalog_actual_evaluation import encoded
        manifest=self.plan();manifest['rows'][0]['after']['scope']='manual mutation'
        manifest['rows'][0]['after_sha256']=sha(encoded(manifest['rows'][0]['after']))
        manifest=seal({k:v for k,v in manifest.items() if k!='manifest_sha256'})
        with self.assertRaises(ValueError):apply_capture_normalization(self.root,manifest,self.root/'backup.sqlite3')
        self.assertEqual(len(self.rows()),1)
