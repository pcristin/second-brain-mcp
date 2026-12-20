import importlib.util
from datetime import datetime,timezone,timedelta
from dataclasses import replace
from triage_test_support import GitVaultTestCase
from test_triage_policy import ChoiceFixture

class WorkerTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.triage_worker'),'triage worker missing')
        from second_brain_mcp.vault import Vault
        from second_brain_mcp.triage_config import TriageConfig
        from second_brain_mcp.triage_store import TriageStore
        from second_brain_mcp.triage_worker import TriageWorker
        self.now=datetime.now(timezone.utc)
        self.vault=Vault(self.root,write_enabled=True,triage_config=TriageConfig(enabled=True,mode='automatic',credential_fingerprint='fixture'))
        self.store=TriageStore(self.root);self.client=ChoiceFixture()
        self.store.set_state('validation',{'valid':True,'model':'jev-1.13.0','policy_version':'jev-project-v2','cases':50,'eligible':20,'incorrect_auto':0})
        self.worker=TriageWorker(self.vault,self.store,self.client,self.vault.triage_config,clock=lambda:self.now)

    def save(self,title='Storage',content='Use SQLite.'):
        return self.vault.save_memory(title=title,content=content,page_type='decision')

    def test_idle_worker_starts_saved_job_immediately(self):
        saved=self.save();due=self.store.get_state('next_due_utc')
        self.worker.run_once()
        job=next(j for j in self.store.jobs() if j['job_id']==saved['classification']['job_id'])
        self.assertEqual(self.client.calls,1);self.assertEqual(job['state'],'completed')
        self.assertEqual(self.store.get_state('next_due_utc'),due)

    def test_uncertain_category_without_entity_never_creates_owner_task(self):
        from second_brain_mcp.triage_review import run_retrospective
        self.worker.client=ChoiceFixture(category='project_context',confidence=.42,probability=.51)
        saved=self.save(content='Implemented the DISTINCT fix in a dedicated worktree.')
        original=(self.root/saved['path']).read_bytes();self.worker.run_once()
        run_retrospective(self.vault,self.store,now=self.now,force=True)
        job=next(j for j in self.store.jobs() if j['job_id']==saved['classification']['job_id'])
        self.assertEqual(job['state'],'completed')
        self.assertEqual(job['decision']['answers']['category']['confidence'],.42)
        self.assertEqual((self.root/saved['path']).read_bytes(),original)
        self.assertFalse((self.root/'reviews/inbox.md').exists())
        with self.store.connection() as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM outbox').fetchone()[0],0)

    def test_low_confidence_project_stays_unassigned_in_audit(self):
        pid=self.vault.register_project(name='Atlas',operation_id='atlas',expected_hashes={})['project']['project_id']
        self.worker.client=ChoiceFixture(category='project_context',project=pid,confidence=.42,probability=.86)
        saved=self.save(content='Atlas stores project state in SQLite.');self.worker.run_once()
        active=[p for p in self.store.all_proposals() if p['active']]
        self.assertEqual(active,[])
        self.assertEqual(self.store.status()['pending_verification'],0)
        self.assertTrue(any(p['action']=='membership' and p['project_id']==pid and not p['eligible'] for p in self.store.all_proposals()))
        self.assertEqual(next(j for j in self.store.jobs() if j['job_id']==saved['classification']['job_id'])['state'],'completed')

    def test_large_archive_yields_one_passage_each_dispatch(self):
        self.save(content='SQLite detail. '*1000)
        self.worker.run_once();job=self.store.jobs()[0]
        self.assertEqual(self.client.calls,1);self.assertEqual(job['state'],'ready');self.assertEqual(len(job['passage_results']),1)
        for _ in range(10):self.worker.run_once()
        self.assertEqual(self.store.jobs()[0]['state'],'completed')

    def test_provider_failure_keeps_saved_memory_and_retry_after(self):
        from second_brain_mcp.typesafe_client import TypeSafeError
        saved=self.save()
        class Limited:
            def evaluate(*a):raise TypeSafeError('rate_limit',90)
        self.worker.client=Limited();self.worker.run_once()
        job=self.store.jobs()[0];self.assertEqual(job['state'],'retry')
        self.assertGreaterEqual(job['not_before'],self.now.timestamp()+90)
        self.assertTrue((self.root/saved['path']).exists())

    def test_disable_during_call_blocks_application(self):
        vault=self.vault
        class Disable(ChoiceFixture):
            def evaluate(self,state,questions):
                result=super().evaluate(state,questions)
                object.__setattr__(vault,'triage_config',replace(vault.triage_config,enabled=False))
                return result
        saved=self.save();self.worker.client=Disable();self.worker.run_once()
        self.assertNotIn('triage_category',(self.root/saved['path']).read_text())

    def test_configuration_reader_rechecks_disable_after_provider_call(self):
        current=[self.vault.triage_config]
        class Disable(ChoiceFixture):
            def evaluate(self,state,questions):
                result=super().evaluate(state,questions);current[0]=replace(current[0],enabled=False);return result
        saved=self.save();self.worker.client=Disable();self.worker.config_reader=lambda:current[0]
        self.worker.run_once()
        self.assertNotIn('triage_category',(self.root/saved['path']).read_text())

    def test_model_switch_during_call_invalidates_old_result(self):
        current=[self.vault.triage_config]
        class Switch(ChoiceFixture):
            def evaluate(self,state,questions):
                result=super().evaluate(state,questions)
                current[0]=replace(current[0],model='jev-1.14.0',credential_fingerprint='new-model')
                return result
        saved=self.save();self.worker.client=Switch();self.worker.config_reader=lambda:current[0]
        self.worker.run_once()
        job=next(j for j in self.store.jobs() if j['job_id']==saved['classification']['job_id'])
        self.assertEqual(job['state'],'invalidated')
        self.assertNotIn('triage_category',(self.root/saved['path']).read_text())
        self.assertFalse(any(p['active'] for p in self.store.all_proposals()))

    def test_stale_inflight_result_queues_current_version(self):
        saved=self.save();path=self.root/saved['path']
        class Edit(ChoiceFixture):
            def evaluate(self,state,questions):
                result=super().evaluate(state,questions);path.write_bytes(path.read_bytes()+b'Owner changed input.\n');return result
        self.worker.client=Edit();self.worker.run_once()
        self.assertEqual(self.store.jobs()[0]['state'],'invalidated')
        self.assertNotIn('triage_category',path.read_text())
        self.git('add',saved['path']);self.git('commit','-qm','owner update')
        self.worker.client=ChoiceFixture();self.worker.run_once()
        self.assertEqual(len(self.store.jobs()),2)

    def test_auth_pauses_until_configuration_changes(self):
        from second_brain_mcp.typesafe_client import TypeSafeError
        self.save()
        class Auth:
            def evaluate(*a):raise TypeSafeError('auth')
        self.worker.client=Auth();self.worker.run_once()
        self.assertEqual(self.store.jobs()[0]['state'],'suspended')
        self.worker.client=self.client;self.worker.run_once();self.assertEqual(self.client.calls,0)
        object.__setattr__(self.vault,'triage_config',replace(self.vault.triage_config,credential_fingerprint='replacement'))
        self.worker.run_once();self.assertEqual(self.client.calls,1)

    def test_own_review_materialization_does_not_requeue_itself(self):
        self.client.category='unclear';self.save()
        self.worker.run_once();count=len(self.store.jobs())
        self.worker.run_once()
        self.assertEqual(len(self.store.jobs()),count)
        self.assertEqual(self.client.calls,1)

    def test_four_request_limit_and_fair_lanes(self):
        import threading,time
        class Concurrent(ChoiceFixture):
            def __init__(self):super().__init__();self.active=0;self.maximum=0;self.lock=threading.Lock()
            def evaluate(self,state,questions):
                with self.lock:self.active+=1;self.maximum=max(self.maximum,self.active)
                time.sleep(.03)
                result=super().evaluate(state,questions)
                with self.lock:self.active-=1
                return result
        for i in range(8):self.save(title='Note '+str(i))
        with self.store.transaction() as db:
            jobs=self.store.jobs()
            db.execute("UPDATE jobs SET lane='retry' WHERE job_id=?",(jobs[-1]['job_id'],))
            db.execute("UPDATE jobs SET lane='backlog' WHERE job_id=?",(jobs[-2]['job_id'],))
        self.worker.client=Concurrent();self.worker.run_once();self.worker.run_once()
        self.assertLessEqual(self.worker.client.maximum,4);self.assertGreater(self.worker.client.maximum,1)
        self.assertEqual({j['lane'] for j in self.store.jobs() if j['state']=='completed'},{'fresh','retry','backlog'})

    def test_retry_floor_starts_after_delayed_provider_response(self):
        from second_brain_mcp.typesafe_client import TypeSafeError
        worker=self.worker;start=self.now;self.save()
        class Delayed:
            def evaluate(*a):
                worker.clock=lambda:start+timedelta(seconds=10)
                raise TypeSafeError('rate_limit',90)
        self.worker.client=Delayed();self.worker.run_once()
        self.assertGreaterEqual(self.store.jobs()[0]['not_before'],(start+timedelta(seconds=100)).timestamp())

    def test_failed_provider_stays_operational_without_owner_review(self):
        from second_brain_mcp.typesafe_client import TypeSafeError
        from second_brain_mcp.triage_review import run_retrospective
        self.save()
        class Malformed:
            def evaluate(*a):raise TypeSafeError('invalid_response')
        self.worker.client=Malformed();self.worker.run_once()
        for _ in range(2):run_retrospective(self.vault,self.store,now=self.now,force=True)
        with self.store.connection() as db:notices=list(db.execute('SELECT * FROM outbox'))
        self.assertEqual(len(notices),0)
        self.assertFalse((self.root/'reviews/inbox.md').exists())
        self.assertEqual(self.store.jobs()[0]['state'],'retry')
        self.assertEqual(self.store.status()['operational_failures']['provider_invalid_response'],1)

    def test_existing_capture_is_not_materialized_for_routine_taxonomy(self):
        review=self.vault.append_review('Capture','Use SQLite.')
        before=(self.root/'reviews/inbox.md').read_bytes()
        self.worker.client=ChoiceFixture(confidence=.70,probability=.75)
        self.worker.run_once()
        self.assertEqual((self.root/'reviews/inbox.md').read_bytes(),before)
        self.assertFalse(any(self.store.get_state('review_binding:'+p['proposal_id']) for p in self.store.all_proposals()))

    def test_more_than_five_proposals_all_bind_to_review(self):
        ids=[]
        for i in range(5):ids.append(self.vault.register_project(name='Project'+str(i),operation_id='project'+str(i),expected_hashes={})['project']['project_id'])
        class Many(ChoiceFixture):
            def evaluate(self,state,questions):
                result=super().evaluate(state,questions)
                for q in questions:
                    if q.startswith('secondary_'):result['answers'][q]={'type':'choice','choice':'yes','probabilities':{'yes':.97,'no':.02,'unclear':.01},'confidence':.97}
                return result
        self.worker.client=Many(project='multiple')
        object.__setattr__(self.vault,'triage_config',replace(self.vault.triage_config,mode='preview'))
        self.save(content='Project0 Project1 Project2 Project3 Project4 share this decision.')
        self.worker.run_once();active=[p for p in self.store.all_proposals() if p['active']]
        self.assertEqual(len(active),6)
        self.assertTrue(all(p.get('review_id') for p in active))
        self.assertEqual(len({p['review_id'] for p in active}),1)

    def test_partial_automatic_success_preserves_compact_audit(self):
        self.worker.client=ChoiceFixture(project='unclear')
        self.save(content='Use SQLite. '*900)
        for _ in range(10):self.worker.run_once()
        proposals=self.store.all_proposals()
        self.assertTrue(proposals)
        for p in proposals:
            self.assertNotIn('passage_results',p['decision'])
            self.assertTrue(all('passage_answers' not in a for a in p['decision']['answers'].values()))


    def test_worker_resolves_proven_duplicate_bound_review(self):
        from second_brain_mcp.triage_save_events import stage_saved_inputs,activate_saved_inputs
        saved=self.save(title='Handled duplicate',content='Already reviewed identical evidence.')
        path=saved['path'];raw=(self.root/path).read_bytes().replace(b'privacy: personal',b'privacy: personal\nstatus: done')
        self.write(path,raw);self.write('wiki/handled.md',raw)
        review=self.vault.append_review('Already handled','Verify retained evidence.')
        self.git('add',path,'wiki/handled.md');self.git('commit','-qm','handled evidence')
        with self.store.transaction() as db:db.execute("UPDATE jobs SET state='invalidated'")
        intents=stage_saved_inputs(self.vault,[path],baseline_rev=self.git('rev-parse','HEAD'))
        jid=intents[0]['job_id']
        with self.store.transaction() as db:
            row=db.execute('SELECT data FROM jobs WHERE job_id=?',(jid,)).fetchone()
            import json
            data=json.loads(row[0]);data['review_id']=review['review_id']
            db.execute('UPDATE jobs SET data=? WHERE job_id=?',(json.dumps(data),jid))
        activate_saved_inputs(self.vault,intents,{'committed':True,'rev':self.git('rev-parse','HEAD')})
        self.worker.client=ChoiceFixture(relationship='duplicate')
        self.worker.run_once()
        from second_brain_mcp.triage_evidence import exact_review_block
        with self.assertRaisesRegex(ValueError,'stale_review'):exact_review_block((self.root/'reviews/inbox.md').read_text(),review['review_id'])

    def test_worker_records_health_progress_without_provider_calls(self):
        from second_brain_mcp.triage_health import triage_health
        self.worker.run_once()
        result=triage_health(self.root,self.vault.triage_config)
        self.assertTrue(result['ok'],result)
        self.assertLess(result['worker_age_seconds'],5)
        self.assertEqual(self.client.calls,0)

    def test_failed_cycle_does_not_refresh_progress(self):
        import time
        from unittest.mock import patch
        from second_brain_mcp.triage_health import record_worker_heartbeat, triage_health
        record_worker_heartbeat(self.root,now=time.time()-900)
        with patch.object(self.worker,'_run_once',side_effect=OSError('fixture')):
            with self.assertRaises(OSError): self.worker.run_once()
        self.assertIn('triage_worker_stale',triage_health(self.root,self.vault.triage_config)['reasons'])

    def test_full_taxonomy_records_split_at_wire_limit_and_keep_independent_checkpoints(self):
        from second_brain_mcp.triage_batching import BatchingClient
        from unittest.mock import patch
        class Provider:
            model='jev-1.13.0'
            def __init__(self):self.calls=0
            def evaluate(self,state,questions):
                if len(questions)>20:raise AssertionError('provider question limit exceeded')
                self.calls+=1;answers={}
                for key,q in questions.items():
                    options=q['criteria']
                    choice=next((c for c in ('durable_decision','none','unrelated','no') if c in options),next(iter(options)))
                    answers[key]={'type':'choice','choice':choice,'confidence':1.,'probabilities':{k:float(k==choice) for k in options}}
                return {'model':self.model,'answers':answers,'usage':{'input_tokens':101}}
        provider=Provider();self.worker.client=provider
        first=self.save(title='First record',content='Use SQLite for storage.')
        second=self.save(title='Second record',content='Keep UTC timestamps.')
        client=BatchingClient(lambda:provider,wait_seconds=.2)
        with patch.object(self.worker,'_classification_client',return_value=client):self.worker.run_once()
        jobs={j['job_id']:j for j in self.store.jobs()}
        selected=[jobs[s['classification']['job_id']] for s in (first,second)]
        self.assertEqual([j['state'] for j in selected],['completed','completed'])
        self.assertTrue(all(j['passage_results'] for j in selected))
        self.assertTrue(set(selected[0]['passage_results']).isdisjoint(selected[1]['passage_results']))
        self.assertEqual(provider.calls,2)
        self.assertEqual(sum(p['usage']['input_tokens'] for j in selected for p in j['passage_results'].values()),202)
