import importlib.util
import json
import os
import sqlite3
from datetime import datetime,timedelta,timezone
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from triage_test_support import GitVaultTestCase

class TriageStoreTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.triage_store'),'durable triage store missing')
        from second_brain_mcp.triage_store import TriageStore
        self.store=TriageStore(self.root)
        self.now=datetime.now(timezone.utc)
        self.job={'path':'wiki/note.md','byte_sha256':'1'*64,'input_fingerprint':'2'*64,'catalog_sha256':'3'*64,'model':'jev-1.13.0','policy_version':'jev-project-v2','raw_path':'','review_id':''}

    def test_bulk_state_lookup_preserves_values_and_missing_keys(self):
        keys = ['owned_metadata:wiki/a.md', 'owned_metadata:wiki/b.md', 'missing']
        self.store.set_state(keys[0], {'scope': 'workspace'})
        self.store.set_state(keys[1], None)
        self.store.set_state('unrequested', 'private fixture')
        self.assertEqual(self.store.get_states(keys), {keys[0]: {'scope': 'workspace'}, keys[1]: None})
        self.assertEqual(self.store.get_states([]), {})

    def ready(self):
        job=self.store.prepare(self.job,baseline_rev=self.git('rev-parse','HEAD'))
        self.store.activate(job['job_id'],self.git('rev-parse','HEAD'))
        return job['job_id']

    def test_intent_is_ineligible_until_activation(self):
        self.store.prepare(self.job,baseline_rev=self.git('rev-parse','HEAD'))
        self.assertEqual(self.store.lease(now=self.now,worker_id='a'),[])

    def test_expired_worker_cannot_complete_released_job(self):
        job_id=self.ready()
        first=self.store.lease(now=self.now,worker_id='a')[0]
        second=self.store.lease(now=self.now+timedelta(seconds=121),worker_id='b')[0]
        with self.assertRaisesRegex(ValueError,'stale_lease'):
            self.store.finish(job_id,first['lease_token'],state='completed')
        self.assertNotEqual(second['lease_token'],first['lease_token'])
        self.assertEqual(self.store.status(job_id)['job']['state'],'running')

    def test_budget_is_atomic_and_unknown_usage_stays_reserved(self):
        self.assertTrue(self.store.reserve('request-a',1_000_000,self.now))
        self.assertFalse(self.store.reserve('request-b',1,self.now))
        self.store.settle('request-a',None)
        self.assertFalse(self.store.reserve('request-c',1,self.now+timedelta(hours=23)))
        self.assertTrue(self.store.reserve('request-d',1,self.now+timedelta(hours=24)))

    def test_concurrent_prepare_deduplicates(self):
        from second_brain_mcp.triage_store import TriageStore
        with ThreadPoolExecutor(max_workers=2) as pool:
            ids=list(pool.map(lambda _:TriageStore(self.root).prepare(self.job,baseline_rev='seed')['job_id'],range(2)))
        self.assertEqual(ids[0],ids[1])
        self.assertEqual(len(self.store.jobs()),1)

    def test_only_committed_replacement_retires_obsolete_owner_proposals(self):
        old_id=self.ready()
        with self.store.transaction() as db:
            db.execute("UPDATE jobs SET state='pending_review' WHERE job_id=?",(old_id,))
            db.execute('INSERT INTO proposals(proposal_id,job_id,data) VALUES(?,?,?)',('a'*64,old_id,json.dumps({'proposal_id':'a'*64,'job_id':old_id})))
        new=self.store.prepare({**self.job,'catalog_sha256':'4'*64},baseline_rev='seed')
        self.assertEqual(self.store.status(old_id)['job']['state'],'pending_review')
        self.assertTrue(self.store.get_proposals(['a'*64])[0]['active'])
        self.store.activate(new['job_id'],self.git('rev-parse','HEAD'))
        self.assertEqual(self.store.status(old_id)['job']['state'],'invalidated')
        self.assertFalse(self.store.get_proposals(['a'*64])[0]['active'])

    def test_permissions_and_snapshot(self):
        job_id=self.ready()
        target=Path(self.temp.name)/'snapshot.sqlite3'
        self.store.snapshot(target)
        self.assertEqual(os.stat(self.store.path).st_mode&0o777,0o600)
        self.assertEqual(os.stat(self.store.path.parent).st_mode&0o777,0o700)
        with sqlite3.connect(target) as db:
            self.assertEqual(db.execute('select job_id from jobs').fetchone()[0],job_id)

    def test_activation_replay_and_progress(self):
        job_id=self.ready()
        first=self.store.lease(now=self.now,worker_id='a')[0]
        self.store.save_progress(job_id,first['lease_token'],{'passage-1':{'choice':'source_evidence'}})
        self.store.finish(job_id,first['lease_token'],state='completed')
        self.store.activate(job_id,'same')
        self.assertEqual(self.store.status(job_id)['job']['state'],'completed')
        self.assertEqual(self.store.status(job_id)['job']['passage_results']['passage-1']['choice'],'source_evidence')

    def test_backup_restores_due_time_outbox_and_referenced_archive(self):
        from scripts.backup_second_brain import create_backup,restore_backup
        self.write('raw/sources/kept.txt',b'original retained evidence\r\n')
        self.write('raw/sources/unreferenced.txt',b'unreferenced')
        self.job['raw_path']='raw/sources/kept.txt'
        self.ready()
        self.store.set_state('schedule',{'next_due_at':'2026-10-04T00:00:00+00:00'})
        self.store.set_state('test_delivery',{'state':'delivery_unknown'})
        archive=create_backup(self.root,Path(self.temp.name)/'backups',service_unit=None)
        restored=Path(self.temp.name)/'restored'
        restore_backup(archive,restored)
        from second_brain_mcp.triage_store import TriageStore
        other=TriageStore(restored)
        self.assertEqual(other.get_state('schedule')['next_due_at'],'2026-10-04T00:00:00+00:00')
        self.assertEqual(other.get_state('test_delivery')['state'],'delivery_unknown')
        self.assertEqual((restored/'raw/sources/kept.txt').read_bytes(),b'original retained evidence\r\n')
        self.assertFalse((restored/'raw/sources/unreferenced.txt').exists())
        self.vault.rebuild_retrieval_index()
        self.assertEqual(self.store.get_state('test_delivery')['state'],'delivery_unknown')

    def test_backup_excludes_sensitive_referenced_source(self):
        from scripts.backup_second_brain import create_backup,restore_backup
        self.write('raw/sources/sensitive.txt','OPENAI_API_KEY=fixture-value\n')
        self.job['raw_path']='raw/sources/sensitive.txt'
        self.ready()
        archive=create_backup(self.root,Path(self.temp.name)/'backups',service_unit=None)
        restored=Path(self.temp.name)/'restored'
        restore_backup(archive,restored)
        self.assertFalse((restored/'raw/sources/sensitive.txt').exists())
