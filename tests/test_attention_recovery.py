from datetime import datetime, timezone, timedelta
from dataclasses import replace
import json
import sqlite3
import time
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from test_triage_policy import ChoiceFixture
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.triage_config import TriageConfig


class AttentionRecoveryTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        object.__setattr__(self.vault, 'triage_config', TriageConfig(enabled=True, mode='automatic'))
        self.store = TriageStore(self.root)
        self.now = datetime.now(timezone.utc)

    def recover(self, client=None, **kw):
        from second_brain_mcp.triage_recovery import run_recovery
        return run_recovery(self.vault, self.store, client or ChoiceFixture(relationship='retained_source'), now=self.now, **kw)

    def test_reconciling_review_jobs_preserves_wiki_generation(self):
        from second_brain_mcp.triage_recovery import reconcile_resolved_jobs
        initial = self.vault.mutations.read_generation()
        self.assertEqual(reconcile_resolved_jobs(self.vault, self.store), 0)
        self.assertEqual(self.vault.mutations.read_generation(), initial)

    def test_integrity_interrupt_preserves_read_availability_and_uncertainty(self):
        from second_brain_mcp import triage_health as module
        module.record_worker_heartbeat(self.root)
        connect = sqlite3.connect
        class Interrupted:
            def __init__(self, *a, **kw): self.db = connect(*a, **kw)
            def execute(self, sql, *a):
                if sql.startswith('PRAGMA quick_check'):
                    error = sqlite3.OperationalError('interrupted')
                    error.sqlite_errorcode = sqlite3.SQLITE_INTERRUPT
                    raise error
                return self.db.execute(sql, *a)
            def __getattr__(self, name): return getattr(self.db, name)
        with patch.object(module.sqlite3, 'connect', Interrupted):
            result = module.triage_health(self.root, self.vault.triage_config)
        self.assertEqual(result['database'], 'ok')
        self.assertEqual(result['integrity'], 'deferred')
        self.assertIn('triage_integrity_check_deferred', result['reasons'])
        self.assertNotIn('triage_database_unavailable', result['reasons'])
        module.record_worker_heartbeat(self.root, now=time.time()-900)
        self.assertIn('triage_worker_stale', module.triage_health(self.root, self.vault.triage_config)['reasons'])

    def test_taxonomy_uncertainty_never_requires_owner(self):
        from second_brain_mcp.triage_review_selection import needs_owner_review
        p={'action':'membership','project_id':'atlas','path':'wiki/a.md','eligible':False,
           'reasons':['confidence_or_abstention'],'required_questions':['project'],
           'decision':{'answers':{'project':{'confidence':.1,'selected_probability':.1}}}}
        self.assertFalse(needs_owner_review(p, self.store))

    def test_unclear_relationship_is_retained_but_real_owner_judgment_escalates(self):
        from second_brain_mcp.triage_review_selection import needs_owner_review
        p={'proposal_id':'a'*64,'action':'conflict_review','path':'wiki/a.md','target_path':'wiki/b.md',
           'eligible':False,'required_questions':['relationship'],
           'decision':{'answers':{'relationship':{'confidence':.49,'selected_probability':.49}}}}
        for choice, expected in [('unclear',False),('historical_record',False),('owner_judgment',True)]:
            self.store.set_state('owner_assessment:'+p['proposal_id'], {'routing_version':'jev-owner-consequential-v2','choice':choice,'confidence':.4,'selected_probability':.4})
            self.assertEqual(needs_owner_review(p,self.store), expected)
        p['decision']['answers']['relationship']['confidence']=.5
        p['decision']['answers']['relationship']['selected_probability']=.5
        self.assertFalse(needs_owner_review(p,self.store))

    def test_safe_source_closure_preserves_external_evidence_and_reconciles_job(self):
        saved=self.vault.ingest_source(title='Article',content='External evidence remains external.')
        path=self.root/saved['summary_path'];before=path.read_bytes()
        rid=saved['review']['review_id']
        with self.store.transaction() as db:
            db.execute("UPDATE jobs SET state='pending_review' WHERE json_extract(data,'$.review_id')=?",(rid,))
        result=self.recover(limit=20)
        self.assertGreater(result['outcomes'].get('resolved',0),0)
        self.assertEqual(path.read_bytes(),before)
        self.assertIn(b'trust_zone: external',before)
        from second_brain_mcp.reviews import review_items
        self.assertEqual(next(r for r in review_items((self.root/'reviews/inbox.md').read_text(),default_status='unresolved') if r['review_id']==rid)['status'],'resolved')
        self.assertFalse(any(j['state']=='pending_review' and j.get('review_id')==rid for j in self.store.jobs()))

    def test_uncertainty_is_quiet_until_evidence_changes(self):
        saved=self.vault.ingest_source(title='Article',content='Uncertain evidence.')
        client=ChoiceFixture(relationship='unclear',confidence=.4)
        first=self.recover(client,limit=20);calls=client.calls
        self.assertEqual(first['outcomes'].get('retained'),1)
        self.recover(client,limit=20)
        self.assertEqual(client.calls,calls)
        self.assertIn('Article',(self.root/'reviews/inbox.md').read_text())
        path=self.root/saved['summary_path'];path.write_bytes(path.read_bytes()+b'New relevant evidence.\n')
        self.git('add',saved['summary_path']);self.git('commit','-qm','new comparison evidence')
        self.recover(client,limit=20)
        self.assertGreater(client.calls,calls)

    def test_new_associated_comparison_during_provider_call_prevents_closure(self):
        from second_brain_mcp.triage_inbox_resolution import assess_inbox_review
        saved=self.vault.ingest_source(title='Article',content='Original external evidence.')
        case=self
        class Racing(ChoiceFixture):
            def evaluate(self,state,questions):
                case.write('wiki/current.md','---\ntitle: Article\nprivacy: personal\ntrust_zone: canonical\n---\nA new current commitment needs reconciliation.\n')
                case.git('add','wiki/current.md');case.git('commit','-qm','new relevant comparison')
                return super().evaluate(state,questions)
        result=assess_inbox_review(self.vault,self.store,Racing(relationship='retained_source'),saved['review']['review_id'],now=self.now,apply=True)
        self.assertEqual(result['status'],'stale')
        from second_brain_mcp.reviews import review_items
        self.assertEqual(review_items((self.root/'reviews/inbox.md').read_text(),default_status='unresolved')[0]['status'],'unresolved')

    def test_withheld_associated_evidence_blocks_closure_without_outbound_call(self):
        saved=self.vault.ingest_source(title='Article',content='Retained external evidence.')
        self.write('wiki/current.md','---\ntitle: Article\nprivacy: sensitive\ntrust_zone: canonical\n---\nA sensitive current owner question.\n')
        self.git('add','wiki/current.md');self.git('commit','-qm','withheld relevant evidence')
        client=ChoiceFixture(relationship='retained_source')
        result=self.recover(client)
        self.assertEqual(result['outcomes'].get('excluded'),1)
        self.assertEqual(client.calls,0)
        from second_brain_mcp.reviews import review_items
        self.assertEqual(review_items((self.root/'reviews/inbox.md').read_text(),default_status='unresolved')[0]['status'],'unresolved')

    def test_provider_failure_backoff_survives_restart_and_keeps_review(self):
        from second_brain_mcp.typesafe_client import TypeSafeError
        self.vault.ingest_source(title='Article',content='Retained evidence.')
        class Failed:
            calls=0
            def evaluate(self,*a):
                self.calls+=1;raise TypeSafeError('transient')
        client=Failed();self.recover(client)
        from second_brain_mcp.triage_recovery import run_recovery
        run_recovery(self.vault,TriageStore(self.root),client,now=self.now+timedelta(seconds=20))
        self.assertEqual(client.calls,1)
        self.assertIn('Article',(self.root/'reviews/inbox.md').read_text())
        self.now+=timedelta(minutes=6);self.recover(client)
        self.assertEqual(client.calls,2)

    def test_sensitive_review_never_calls_provider_or_closes(self):
        self.vault.append_review('Private','Owner-only sensitive evidence.',privacy='sensitive')
        client=ChoiceFixture(relationship='historical_record')
        result=self.recover(client)
        self.assertEqual(client.calls,0)
        self.assertEqual(result['outcomes'].get('excluded'),1)
        self.assertIn('Private',(self.root/'reviews/inbox.md').read_text())

    def test_cycle_lease_prevents_concurrent_provider_work(self):
        self.store.set_state('attention_recovery_lease',{'token':'other','until':self.now.timestamp()+900})
        self.assertEqual(self.recover()['state'],'busy')

    def test_unrelated_capture_cannot_reset_backoff_or_starve_later_reviews(self):
        for i in range(4):self.vault.ingest_source(title='Article '+str(i),content='Uncertain evidence '+str(i))
        client=ChoiceFixture(relationship='unclear',confidence=.4)
        self.assertEqual(self.recover(client)['processed'],3)
        self.write('wiki/unrelated.md','---\ntitle: Unrelated\nprivacy: personal\n---\nNew independent memory.\n')
        self.git('add','wiki/unrelated.md');self.git('commit','-qm','unrelated capture')
        self.assertEqual(self.recover(client)['processed'],1)
        self.assertEqual(client.calls,4)

    def test_old_routing_assessment_is_reassessed_before_owner_escalation(self):
        from second_brain_mcp.triage_review_selection import needs_owner_review,context_check_pending
        p={'proposal_id':'c'*64,'action':'conflict_review','target_path':'wiki/b.md',
           'required_questions':['relationship'],'decision':{'answers':{'relationship':{'confidence':.3,'selected_probability':.4}}}}
        self.store.set_state('owner_assessment:'+p['proposal_id'],{'routing_version':'jev-owner-context-v1','choice':'owner_judgment','confidence':.3,'selected_probability':.4})
        self.assertFalse(needs_owner_review(p,self.store))
        self.assertTrue(context_check_pending(p,self.store))

    def test_provider_retry_after_and_pending_disposition(self):
        from second_brain_mcp.typesafe_client import TypeSafeError
        saved=self.vault.ingest_source(title='Article',content='Retained evidence.')
        with self.store.transaction() as db:db.execute("UPDATE jobs SET state='pending_review'")
        class Limited:
            def evaluate(self,*a):raise TypeSafeError('rate_limit',3600)
        self.recover(Limited())
        receipt=self.store.get_state('attention_recovery:'+saved['review']['review_id'])
        self.assertEqual(receipt['next_at'],self.now.timestamp()+3600)
        self.assertEqual(self.vault.triage_status()['autonomous_pending'],1)
        self.assertEqual(self.vault.triage_status()['retained_unverified'],0)

    def test_old_policy_validation_cannot_authorize_new_metadata_gate(self):
        from second_brain_mcp.triage_evidence import build_triage_bundle
        from second_brain_mcp.triage_policy import classify_bundle,evaluate_eligibility
        saved=self.vault.save_memory(title='Decision',content='Use SQLite.',page_type='decision')
        bundle=build_triage_bundle(self.vault,saved['path'])
        decision=classify_bundle(ChoiceFixture(confidence=.8,probability=.8),bundle,reserve_request=lambda *a:True,settle_request=lambda *a:None,max_requests=1000)['decision']
        old={'valid':True,'model':'jev-1.13.0','policy_version':'jev-project-v1','cases':50,'eligible':20,'incorrect_auto':0}
        self.assertFalse(any(a['eligible'] for a in evaluate_eligibility(decision,bundle,old)['actions']))

    def test_health_attention_distinguishes_recovery_from_missing_evidence(self):
        from second_brain_mcp.health_policy import health_attention
        queue={'recent':[{'status':'running','updated_at':self.now.isoformat()}]}
        result=health_attention(['retrieval_stale','vectors_pending','slo_insufficient_data','triage_integrity_check_deferred'],queue,now=self.now)
        self.assertFalse(result['action_required'])
        self.assertEqual(result['recovering_reasons'],['retrieval_stale','vectors_pending'])
        self.assertIn('slo_insufficient_data',result['unverified_reasons'])
        self.assertTrue(health_attention(['triage_database_corrupt'],queue,now=self.now)['action_required'])
        queue['recent'][0]['updated_at']=(self.now-timedelta(hours=1)).isoformat()
        self.assertTrue(health_attention(['vectors_pending'],queue,now=self.now)['action_required'])

    def test_obsolete_unknown_ack_is_reconciled_without_rewriting_attempt(self):
        data={'proposal_ids':['a'*64],'attempt_count':1,'attempt_id':'attempt'}
        with self.store.transaction() as db:
            db.execute("INSERT INTO outbox VALUES(?,?,?,'delivery_unknown',?,0)",('notice','b'*16,'a'*64,json.dumps(data)))
            db.execute("INSERT INTO attempts VALUES('attempt','notice','delivery_unknown',?)",(json.dumps({'reason':'acknowledgement_missing','message_id':None}),))
        self.recover()
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT state FROM outbox').fetchone()[0],'delivery_unknown')
            self.assertIn('acknowledgement_missing',db.execute('SELECT data FROM attempts').fetchone()[0])
        result=self.vault.triage_status()
        self.assertEqual(result['delivery_errors'],1)
        self.assertEqual(result['delivery_action_required'],0)
        self.assertEqual(result['delivery_reconciled'],1)
