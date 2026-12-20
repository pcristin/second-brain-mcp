"""Writer-registered ignored originals remain durable and untrusted."""
import concurrent.futures
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest

import test_attributed_capture_recall as support
from second_brain_mcp.attributed_capture_store import register_record, search_records, snapshot_records, DB_REL
from second_brain_mcp.vault import Vault


class AttributedStoreTests(unittest.TestCase):
    setUp = support.AttributedCaptureTests.setUp
    git = support.AttributedCaptureTests.git
    retain = support.AttributedCaptureTests.retain
    find = support.AttributedCaptureTests.find
    def ignore_raw(self):
        (self.root/'.gitignore').write_text('raw/sources/**\n.second-brain-state/**\n')
        self.git('add','.gitignore');self.git('commit','-qm','production ignore policy')

    def evidence(self,path):
        from second_brain_mcp.source_connections import parse_raw_source
        raw=(self.root/path).read_bytes();doc=parse_raw_source(path,path,raw)
        return {'path':path,'content_sha256':hashlib.sha256(raw).hexdigest(),'payload_sha256':doc.content_sha256}

    def test_ignored_writer_registration_restart_and_tamper(self):
        self.ignore_raw(); path=self.retain('Ultramarine ignored original.')
        self.assertEqual(self.find('Ultramarine')[0],[])
        receipt=register_record(self.root,self.evidence(path))
        self.assertTrue(receipt['registered']);self.assertFalse(receipt['replayed'])
        self.assertTrue(register_record(self.root,self.evidence(path))['replayed'])
        restarted=Vault(self.root)
        got=restarted.recall_context('Ultramarine',include_semantic=False,refresh_index=False)
        self.assertEqual(got['attributed_context'][0]['path'],path)
        self.assertFalse(got['attributed_context'][0]['verified'])
        original_evidence=self.evidence(path)
        (self.root/path).write_text((self.root/path).read_text()+'tamper')
        self.assertEqual(self.find('Ultramarine')[0],[])
        self.assertFalse(self.find('Ultramarine')[1]['discovery_complete'])
        with self.assertRaises(ValueError):register_record(self.root,original_evidence)

    def test_concurrent_idempotent_registration_and_snapshot(self):
        self.ignore_raw(); path=self.retain('Cerulean durable original.')
        evidence=self.evidence(path)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            receipts=list(pool.map(lambda _:register_record(self.root,evidence),range(8)))
        self.assertEqual(sum(not r['replayed'] for r in receipts),1)
        rows,more=search_records(self.root,['Cerulean'],limit=1)
        self.assertEqual(len(rows),1);self.assertFalse(more)
        with tempfile.TemporaryDirectory() as directory:
            snapshot=Path(directory)/'registry.sqlite3'
            references=snapshot_records(self.root,snapshot)
            self.assertEqual(references[0]['path'],path)
            with sqlite3.connect(snapshot) as db:
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        self.assertEqual((self.root/DB_REL).stat().st_mode & 0o777,0o600)

    def test_record_roundtrip_with_real_production_ignore_policy(self):
        self.ignore_raw()
        result=self.vault.capture_memory(content='Chartreuse original preference.',purpose='record')
        self.assertFalse(result['commit']['committed'])
        self.assertEqual(result['recording']['status'],'complete')
        got=self.vault.recall_context('Chartreuse',include_semantic=False,refresh_index=False)
        self.assertEqual(len(got['attributed_context']),1)
        self.assertEqual(self.git('ls-files','raw/sources').strip(),b'')

    def test_requested_review_links_actual_obligation_without_claiming_completion(self):
        self.ignore_raw()
        result=self.vault.capture_memory(content='Periwinkle choice remains open.',purpose='request_review')
        item=self.find('Periwinkle')[0][0]
        self.assertEqual(item['requested_action']['status'],'pending')
        self.assertEqual(item['requested_action']['review_id'],result['requested_action']['review_id'])
        self.assertFalse(item['verified'])

    def test_registry_symlink_is_rejected(self):
        self.ignore_raw();path=self.retain('Azure source.')
        with tempfile.TemporaryDirectory() as directory:
            state=self.root/'.second-brain-state'
            import shutil
            if state.exists():shutil.rmtree(state)
            state.symlink_to(directory,target_is_directory=True)
            with self.assertRaises(ValueError):register_record(self.root,self.evidence(path))

    def test_restored_registry_and_originals_work_without_git(self):
        self.ignore_raw();path=self.retain('Celadon restored original.')
        register_record(self.root,self.evidence(path))
        with tempfile.TemporaryDirectory() as directory:
            restored=Path(directory)
            import shutil
            shutil.copytree(self.root/'raw',restored/'raw')
            (restored/'.second-brain-state').mkdir()
            snapshot_records(self.root,restored/DB_REL)
            from second_brain_mcp.attributed_capture_recall import attributed_capture_context
            items,status=attributed_capture_context(restored,'Celadon')
            self.assertEqual(len(items),1)
            self.assertEqual(items[0]['path'],path)
            self.assertFalse(items[0]['verified'])

    def test_corrupt_registry_does_not_fall_back_to_unsigned_originals(self):
        self.ignore_raw();path=self.retain('Indanthrone source.')
        register_record(self.root,self.evidence(path))
        (self.root/DB_REL).write_bytes(b'corrupt registry')
        items,status=self.find('Indanthrone')
        self.assertEqual(items,[]);self.assertFalse(status['discovery_complete'])

    def test_missing_registered_original_reports_incomplete_and_keeps_valid_result(self):
        self.ignore_raw()
        first=self.retain('Vermilion first report.')
        second=self.retain('Vermilion second report.')
        register_record(self.root,self.evidence(first));register_record(self.root,self.evidence(second))
        (self.root/first).unlink()
        items,status=self.find('Vermilion')
        self.assertEqual([i['path'] for i in items],[second])
        self.assertFalse(status['discovery_complete'])
        self.assertIn('registered_source_unavailable_or_changed',status['warnings'])

    def test_missing_registry_cannot_certify_absence(self):
        self.ignore_raw();path=self.retain('Bistre original.')
        register_record(self.root,self.evidence(path));(self.root/DB_REL).unlink()
        items,status=self.find('Bistre')
        self.assertEqual(items,[]);self.assertFalse(status['discovery_complete'])
        self.assertIn('attributed_registry_absent',status['warnings'])


if __name__=='__main__':unittest.main()
