import importlib.util
from dataclasses import replace
from datetime import datetime,timezone
from pathlib import Path
from triage_test_support import GitVaultTestCase
from test_triage_policy import ChoiceFixture

class IntegrationTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.assertIsNotNone(importlib.util.find_spec('scripts.evaluate_triage'),'triage evaluator missing')
        from second_brain_mcp.vault import Vault
        from second_brain_mcp.triage_config import TriageConfig
        from second_brain_mcp.triage_store import TriageStore
        from second_brain_mcp.triage_worker import TriageWorker
        self.vault=Vault(self.root,write_enabled=True,triage_config=TriageConfig(enabled=True,mode='automatic'))
        self.store=TriageStore(self.root)
        self.store.set_state('validation',{'valid':True,'model':'jev-1.13.0','policy_version':'jev-project-v2','cases':50,'eligible':20,'incorrect_auto':0})
        self.worker=TriageWorker(self.vault,self.store,ChoiceFixture(),self.vault.triage_config)

    def test_full_save_classify_apply_replay_restore(self):
        from second_brain_mcp.triage_apply import apply_triage_proposals
        from second_brain_mcp.triage_store import TriageStore
        saved=self.vault.save_memory(title='Integration choice',content='Use a durable SQLite ledger.',page_type='decision')
        self.assertEqual(saved['classification']['status'],'queued')
        self.worker.run_once();job=self.store.jobs()[0];self.assertEqual(job['state'],'completed')
        receipt=self.store.get_state('applied:'+job['job_id'])
        replay=apply_triage_proposals(self.vault,receipt['proposal_ids'],receipt['operation_id'],mode='automatic')
        self.assertTrue(replay['already_applied'])
        restored=self.root/'restored';(restored/'.second-brain-state').mkdir(parents=True)
        self.store.snapshot(restored/'.second-brain-state/triage.sqlite3')
        self.assertEqual(TriageStore(restored).get_state('applied:'+job['job_id']),receipt)

    def test_disable_blocks_new_auto_actions_but_keeps_saved_memory(self):
        object.__setattr__(self.vault,'triage_config',replace(self.vault.triage_config,enabled=False))
        saved=self.vault.save_memory(title='Disabled safe save',content='Preserve saved memory.',page_type='decision')
        self.worker.run_once();self.assertEqual(len(self.store.jobs()),0)
        self.assertTrue((self.root/saved['path']).exists())

    def test_expired_or_future_dated_facts_do_not_auto_apply(self):
        for name,datefield,date in [('expired','valid_until','2020-01-01T00:00:00Z'),('future','valid_from','2999-01-01T00:00:00Z')]:
            self.vault.save_memory(title=name,content='Durable storage choice.',page_type='decision',**{datefield:date})
        self.worker.run_once()
        self.assertFalse(any(self.store.get_state('applied:'+j['job_id']) for j in self.store.jobs()))

    def test_two_workers_share_four_request_capacity(self):
        from second_brain_mcp.triage_store import TriageStore
        for i in range(6):
            job=self.store.prepare({'path':'wiki/fake'+str(i)+'.md','input_fingerprint':str(i)},'baseline')
            self.store.activate(job['job_id'],'commit')
        now=datetime.now(timezone.utc)
        first=self.store.lease(now=now,worker_id='first',limit=4)
        second=TriageStore(self.root).lease(now=now,worker_id='second',limit=4)
        self.assertLessEqual(len(first)+len(second),4)

    def test_preview_is_bounded_and_full_passage_audit_remains_in_job(self):
        object.__setattr__(self.vault,'triage_config',replace(self.vault.triage_config,mode='preview'))
        self.vault.save_memory(title='Large audited note',content='Storage context. '*600,page_type='decision')
        for _ in range(5):self.worker.run_once()
        job=self.store.jobs()[0];self.assertGreater(len(job['decision']['passage_results']),1)
        proposal=self.vault.preview_triage()['proposals'][0]
        self.assertNotIn('passage_results',proposal['decision'])
        self.assertIn('decision_sha256',proposal)
