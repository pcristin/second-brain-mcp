import os
from unittest.mock import patch
from triage_test_support import GitVaultTestCase

class OwnerRoutingTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        from second_brain_mcp.triage_store import TriageStore
        self.store=TriageStore(self.root)

    def proposal(self,score=.49,action='membership'):
        return {'proposal_id':'a'*64,'action':action,'path':'wiki/a.md','target_path':'wiki/b.md','project_id':'atlas','active':True,'eligible':False,'reasons':['confidence_or_abstention'] if action=='membership' else ['conflict'],'required_questions':['project'],'decision':{'answers':{'project':{'confidence':score,'selected_probability':.9}}},'lifecycle':{'status':'active'},'input_fingerprint':'1'*64,'candidate_fingerprints':{'wiki/b.md':'2'*64}}

    def test_medium_is_audited_without_owner_task(self):
        from second_brain_mcp.triage_review_selection import needs_owner_review
        for score in (.5,.81,.9499):self.assertFalse(needs_owner_review(self.proposal(score),self.store))
        self.assertFalse(needs_owner_review(self.proposal(.4999),self.store))
        self.assertFalse(needs_owner_review(dict(self.proposal(),lifecycle={'status':'archived'}),self.store))

    def test_relationship_requires_context_check_and_low_original_score(self):
        from second_brain_mcp.triage_review_selection import needs_owner_review
        p=self.proposal(action='conflict_review')
        self.assertFalse(needs_owner_review(p,self.store))
        self.store.set_state('owner_assessment:'+p['proposal_id'],{'routing_version':'jev-owner-consequential-v2','choice':'owner_judgment','confidence':.4,'selected_probability':.6})
        self.assertTrue(needs_owner_review(p,self.store))
        self.assertFalse(needs_owner_review(dict(p,decision={'answers':{'project':{'confidence':.81,'selected_probability':.9}}}),self.store))
        self.store.set_state('owner_assessment:'+p['proposal_id'],{'routing_version':'jev-owner-consequential-v2','choice':'historical_record','confidence':.37,'selected_probability':.53})
        self.assertFalse(needs_owner_review(p,self.store))

    def test_validity_does_not_use_category_confidence(self):
        from second_brain_mcp.triage_review_selection import needs_owner_review
        p=dict(self.proposal(.2,'classify'),reasons=['stale_lifecycle'])
        self.assertFalse(needs_owner_review(p,self.store))
        self.store.set_state('owner_assessment:'+p['proposal_id'],{'routing_version':'jev-owner-consequential-v2','choice':'unclear','confidence':.3,'selected_probability':.4})
        self.assertFalse(needs_owner_review(p,self.store))
        self.store.set_state('owner_assessment:'+p['proposal_id'],{'routing_version':'jev-owner-consequential-v2','choice':'owner_judgment','confidence':.3,'selected_probability':.4})
        self.assertTrue(needs_owner_review(p,self.store))
        self.store.set_state('owner_assessment:'+p['proposal_id'],{'routing_version':'jev-owner-consequential-v2','choice':'historical_record','confidence':.98,'selected_probability':.98})
        self.assertFalse(needs_owner_review(p,self.store))

    def test_symmetric_pair_only_one_owner_card(self):
        from second_brain_mcp.triage_review_selection import owner_proposals
        a=self.proposal(action='conflict_review');b=dict(a,proposal_id='b'*64,path='wiki/b.md',target_path='wiki/a.md',input_fingerprint='2'*64,candidate_fingerprints={'wiki/a.md':'1'*64})
        for p in (a,b):self.store.set_state('owner_assessment:'+p['proposal_id'],{'routing_version':'jev-owner-consequential-v2','choice':'owner_judgment','confidence':.3,'selected_probability':.6})
        self.assertEqual(len(owner_proposals([b,a],self.store)),1)

    def test_budget_environment_and_fail_closed(self):
        from second_brain_mcp.triage_config import TriageConfig
        with patch.dict(os.environ,{'SECOND_BRAIN_TRIAGE_ENABLED':'1','SECOND_BRAIN_TRIAGE_TOKEN_BUDGET':'5000000'}):
            self.assertEqual(TriageConfig.from_environment().token_budget,5_000_000)
        for bad in ('-1','unlimited','100000001'):
            with patch.dict(os.environ,{'SECOND_BRAIN_TRIAGE_ENABLED':'1','SECOND_BRAIN_TRIAGE_TOKEN_BUDGET':bad}):self.assertFalse(TriageConfig.from_environment().enabled)

    def test_raise_cap_preserves_usage_and_wakes_only_budget_jobs(self):
        from datetime import datetime,timezone
        now=datetime.now(timezone.utc)
        self.assertTrue(self.store.reserve('old',1_000_000,now))
        self.assertFalse(self.store.reserve('blocked',1,now))
        self.store.configure_budget(5_000_000,now)
        self.assertTrue(self.store.reserve('new',1,now))
        self.assertEqual(self.store.status()['local_token_budget']['used_24h'],1_000_001)
        self.assertEqual(self.store.status()['local_token_budget']['limit_24h'],5_000_000)

    def test_released_reservations_recheck_old_budget_waits_without_provider_retry_storm(self):
        from datetime import datetime,timezone,timedelta
        now=datetime.now(timezone.utc)
        self.store.configure_budget(5_000_000,now)
        self.assertTrue(self.store.reserve('inflight',5_000_000,now))
        template={'path':'wiki/note.md','byte_sha256':'1'*64,'input_fingerprint':'2'*64,'catalog_sha256':'3'*64,'model':'jev-1.13.0','policy_version':'jev-project-v2','raw_path':'','review_id':''}
        job=self.store.prepare(template,baseline_rev='seed')
        self.store.activate(job['job_id'],'seed')
        leased=self.store.lease(now=now,worker_id='test',limit=1)[0]
        self.store.finish(job['job_id'],leased['lease_token'],state='deferred',reason='budget',not_before=now+timedelta(hours=12))
        self.store.settle('inflight',100)
        self.store.configure_budget(5_000_000,now)
        remaining=self.store.jobs()[0]['not_before']-now.timestamp()
        self.assertGreater(remaining,0)
        self.assertLessEqual(remaining,300)
        self.assertEqual(self.store.lease(now=now,worker_id='early',limit=1),[])
        self.assertEqual(len(self.store.lease(now=now+timedelta(minutes=6),worker_id='later',limit=1)),1)

    def test_context_request_is_screened_cached_and_budgeted(self):
        from datetime import datetime,timezone
        from second_brain_mcp.triage_evidence import build_triage_bundle
        from second_brain_mcp.triage_owner_judgment import assess_owner_judgments
        from test_triage_policy import ChoiceFixture
        self.write('wiki/a.md','---\ntitle: Task state\nprivacy: personal\n---\nThe commit is local.\n')
        self.write('wiki/b.md','---\ntitle: Task state\nprivacy: personal\n---\nThe same commit was later published.\n')
        bundle=build_triage_bundle(self.vault,'wiki/a.md');p=self.proposal(action='conflict_review')
        p['candidate_fingerprints']=bundle['candidate_fingerprints']
        client=ChoiceFixture(relationship='historical_record');now=datetime.now(timezone.utc)
        self.assertTrue(assess_owner_judgments(bundle,[p],self.store,client,now))
        self.assertEqual(client.calls,1)
        self.assertFalse(__import__('second_brain_mcp.triage_review_selection',fromlist=['needs_owner_review']).needs_owner_review(p,self.store))
        self.assertTrue(assess_owner_judgments(bundle,[p],self.store,client,now));self.assertEqual(client.calls,1)
        self.assertGreater(self.store.status()['local_token_budget']['used_24h'],0)
        p=dict(p,proposal_id='c'*64);bundle=dict(bundle,reasons=['private_input'])
        self.assertTrue(assess_owner_judgments(bundle,[p],self.store,client,now));self.assertEqual(client.calls,1)

    def test_cap_change_only_wakes_budget_deferrals(self):
        from datetime import datetime,timezone,timedelta
        now=datetime.now(timezone.utc)
        template={'path':'wiki/note.md','byte_sha256':'1'*64,'input_fingerprint':'2'*64,'catalog_sha256':'3'*64,'model':'jev-1.13.0','policy_version':'jev-project-v2','raw_path':'','review_id':''}
        for index,reason in enumerate(('budget','disabled','transient')):
            j=self.store.prepare(dict(template,path=f'wiki/{index}.md'),baseline_rev='seed')
            self.store.activate(j['job_id'],'seed');leased=self.store.lease(now=now,worker_id='a')[0]
            self.store.finish(j['job_id'],leased['lease_token'],state='deferred',reason=reason,not_before=now+timedelta(days=1))
        self.assertEqual(self.store.configure_budget(5_000_000,now),1)
        self.assertEqual(sum(j['state']=='ready' for j in self.store.jobs()),1)

    def test_concurrent_clients_share_configured_cap(self):
        from datetime import datetime,timezone
        from concurrent.futures import ThreadPoolExecutor
        from second_brain_mcp.triage_store import TriageStore
        now=datetime.now(timezone.utc);self.store.configure_budget(5_000_000,now)
        with ThreadPoolExecutor(max_workers=6) as pool:
            results=list(pool.map(lambda n:TriageStore(self.root).reserve(str(n),1_000_000,now),range(6)))
        self.assertEqual(sum(results),5)
        self.assertEqual(self.store.status()['local_token_budget']['used_24h'],5_000_000)

    def test_large_context_remains_pending_without_owner_card(self):
        from datetime import datetime,timezone
        from second_brain_mcp.triage_evidence import build_triage_bundle
        from second_brain_mcp.triage_owner_judgment import assess_owner_judgments
        from second_brain_mcp.triage_review_selection import context_check_pending,needs_owner_review
        from test_triage_policy import ChoiceFixture
        self.write('wiki/a.md','---\ntitle: State\nprivacy: personal\n---\n'+('The source has substantial historical detail. '*1200))
        self.write('wiki/b.md','---\ntitle: State\nprivacy: personal\n---\nLater detail.\n')
        bundle=build_triage_bundle(self.vault,'wiki/a.md');p=self.proposal(action='conflict_review');p['candidate_fingerprints']=bundle['candidate_fingerprints']
        client=ChoiceFixture(relationship='owner_judgment')
        self.assertTrue(assess_owner_judgments(bundle,[p],self.store,client,datetime.now(timezone.utc)))
        self.assertEqual(client.calls,0);self.assertTrue(context_check_pending(p,self.store));self.assertFalse(needs_owner_review(p,self.store))

    def test_pair_identity_survives_owned_metadata_writes(self):
        from datetime import datetime,timezone
        from second_brain_mcp.triage_evidence import build_triage_bundle
        from second_brain_mcp.triage_owner_judgment import assess_owner_judgments
        from second_brain_mcp.triage_review_selection import pair_key
        from test_triage_policy import ChoiceFixture
        self.write('wiki/a.md','---\ntitle: State\nprivacy: personal\n---\nFirst state.\n')
        self.write('wiki/b.md','---\ntitle: State\nprivacy: personal\n---\nSecond state.\n')
        bundle=build_triage_bundle(self.vault,'wiki/a.md');p=self.proposal(action='conflict_review');p['candidate_fingerprints']=bundle['candidate_fingerprints']
        client=ChoiceFixture(relationship='owner_judgment');now=datetime.now(timezone.utc)
        assess_owner_judgments(bundle,[p],self.store,client,now);before=pair_key(p,self.store)
        path=self.root/'wiki/a.md';path.write_text(path.read_text().replace('privacy: personal','privacy: personal\ntriage_category: project_context'))
        self.store.set_state('owned_metadata:wiki/a.md',{'triage_category':'project_context'})
        bundle=build_triage_bundle(self.vault,'wiki/b.md');other=dict(p,proposal_id='d'*64,path='wiki/b.md',target_path='wiki/a.md',candidate_fingerprints=bundle['candidate_fingerprints'])
        assess_owner_judgments(bundle,[other],self.store,client,now)
        self.assertEqual(pair_key(other,self.store),before)

    def test_pair_dispatch_claim_is_atomic_and_owner_checked(self):
        from concurrent.futures import ThreadPoolExecutor
        from second_brain_mcp.triage_store import TriageStore
        with ThreadPoolExecutor(max_workers=6) as pool:
            claims=list(pool.map(lambda n:TriageStore(self.root).claim_notice_pair('pair',str(n),str(n)),range(6)))
        self.assertEqual(sum(claims),1);winner=str(claims.index(True))
        self.store.finish_notice_pair('pair','wrong','wrong','failed')
        self.assertFalse(self.store.claim_notice_pair('pair','later','later'))
        self.store.finish_notice_pair('pair',winner,winner,'failed')
        self.assertTrue(self.store.claim_notice_pair('pair','later','later'))
        self.store.finish_notice_pair('pair','later','later','delivery_unknown')
        self.assertFalse(self.store.claim_notice_pair('pair','again','again'))
