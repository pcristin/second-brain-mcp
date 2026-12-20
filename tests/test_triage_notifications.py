import importlib.util
from datetime import datetime,timezone,timedelta
import json
import subprocess
from triage_test_support import GitVaultTestCase

class NotificationTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.triage_notifications'),'triage notifications missing')
        from second_brain_mcp.triage_store import TriageStore
        from second_brain_mcp.triage_notifications import render_review_card,drain_outbox
        self.store=TriageStore(self.root);self.render=render_review_card;self.drain=drain_outbox
        self.now=datetime.now(timezone.utc);self.rid='1'*16;self.pid='a'*64;self.calls=[]
        self.proposal={'proposal_id':self.pid,'review_id':self.rid,'active':True,'action':'membership','category':'project_context','project_id':'atlas','project_name':'Atlas','required_questions':['project'],'path':'wiki/note.md','citations':['wiki/note.md'],'reasons':['confidence_or_abstention'],'decision':{'answers':{'project':{'confidence':.4,'selected_probability':.9}},'coverage':{'examined_bytes':100,'total_bytes':100,'complete':True}}}
        with self.store.transaction() as db:db.execute('INSERT INTO proposals(proposal_id,job_id,data) VALUES(?,?,?)',(self.pid,'fixture',json.dumps(self.proposal)))
        self.metadata_proposal=dict(self.proposal)
        self.proposal.update(action='conflict_review',target_path='wiki/current.md',reasons=['conflict'])
        with self.store.transaction() as db:db.execute('UPDATE proposals SET data=? WHERE proposal_id=?',(json.dumps(self.proposal),self.pid))
        self.store.set_state('owner_assessment:'+self.pid,{'routing_version':'jev-owner-consequential-v2','choice':'owner_judgment','confidence':.3,'selected_probability':.6})
        self.write('reviews/inbox.md','## <script>Project</script>\n- Review ID: '+self.rid+'\n- Status: unresolved\n- Privacy: personal\n- Context: Verify.\n')

    def runner(self,argv,**kwargs):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv,0,json.dumps({'action':'send','channel':'telegram','payload':{'ok':True,'messageId':'42','chatId':'10000001'}}),'')

    def test_unknown_delivery_is_not_resent(self):
        self.store.enqueue_notice(self.rid,self.pid)
        def timeout(argv,**kwargs):self.calls.append(argv);raise subprocess.TimeoutExpired(argv,10)
        self.drain(self.store,owner_id='10000001',runner=timeout,now=self.now)
        self.drain(self.store,owner_id='10000001',runner=timeout,now=self.now+timedelta(days=3))
        self.assertEqual(len(self.calls),1)
        with self.store.connection() as db:self.assertEqual(db.execute('SELECT state FROM outbox').fetchone()[0],'delivery_unknown')

    def test_acknowledgement_and_unchanged_later_are_quiet(self):
        self.store.enqueue_notice(self.rid,self.pid)
        self.drain(self.store,owner_id='10000001',runner=self.runner,now=self.now)
        self.store.enqueue_notice(self.rid,self.pid)
        self.drain(self.store,owner_id='10000001',runner=self.runner,now=self.now+timedelta(days=3))
        self.assertEqual(len(self.calls),1)
        with self.store.connection() as db:
            row=db.execute('SELECT state,data FROM attempts').fetchone()
        self.assertEqual(row['state'],'delivered');self.assertEqual(json.loads(row['data'])['message_id'],'42')

    def test_card_escapes_html_and_binds_exact_review(self):
        card=self.render({'review_id':self.rid,'title':'<script>Project</script>'},self.metadata_proposal)
        self.assertIn('` <script>Project</script> `',card['message'])
        values=[b['value'] for block in card['presentation']['blocks'] for b in block['buttons']]
        self.assertIn('review:apply:'+self.rid,values)
        self.assertIn('review:details:'+self.rid,values)

    def test_card_uses_cli_markdown_with_literal_untrusted_text(self):
        card=self.render({'review_id':self.rid,'title':'<h3>**Project**</h3> &copy;'},self.metadata_proposal)
        self.assertTrue(card['message'].startswith('**Link this memory to Atlas?**\n'))
        self.assertIn('` <h3>**Project**</h3> &copy; `',card['message'])
        self.assertNotIn('PRIORITY',card['message'])
        self.assertIn('\n\n**Your choice**\n',card['message'])
        self.assertNotIn('<br>',card['message']);self.assertNotIn('<hr>',card['message'])

    def test_details_uses_markdown_sections_and_escapes_evidence(self):
        from second_brain_mcp.triage_notifications import render_details
        details=render_details({'review_id':self.rid,'title':'<script>Project</script>'},dict(self.proposal,citations=['wiki/[unsafe](https://example.com).md']))
        for heading in ('📌 IDENTITY','⚠️ WHY FLAGGED','🔗 EVIDENCE','💡 RECOMMENDATION'):
            self.assertIn('**'+heading+'**\n',details)
        self.assertIn('wiki/\\[unsafe\\]\\(https://example\\.com\\)\\.md',details)
        self.assertIn('` <script>Project</script> `',details);self.assertNotIn('<h3>',details);self.assertNotIn('<br>',details)

    def test_html_like_text_cannot_close_its_markdown_code_span(self):
        card=self.render({'review_id':self.rid,'title':'`<b>Title``</b>`'},self.metadata_proposal)
        self.assertIn('``` `<b>Title``</b>` ```',card['message'])

    def test_promotion_cards_never_offer_metadata_apply(self):
        card=self.render({'review_id':self.rid,'title':'Source'},dict(self.proposal,action='conflict_review'))
        values=[b['value'] for block in card['presentation']['blocks'] for b in block['buttons']]
        self.assertNotIn('review:apply:'+self.rid,values)

    def test_confirmed_predispatch_failure_can_retry(self):
        self.store.enqueue_notice(self.rid,self.pid)
        def missing(argv,**kwargs):raise FileNotFoundError()
        self.drain(self.store,owner_id='10000001',runner=missing,now=self.now)
        self.drain(self.store,owner_id='10000001',runner=self.runner,now=self.now+timedelta(minutes=10))
        self.assertEqual(len(self.calls),1)

    def test_unacknowledged_crash_attempt_becomes_unknown(self):
        notice=self.store.enqueue_notice(self.rid,self.pid)
        self.store.begin_delivery(notice['notice_id'],self.now)
        self.drain(self.store,owner_id='10000001',runner=self.runner,now=self.now+timedelta(days=3))
        self.assertEqual(len(self.calls),0)

    def test_nonowner_and_group_callbacks_cannot_write(self):
        from second_brain_mcp.triage_notifications import callback_is_owner
        self.assertFalse(callback_is_owner(sender_id='other',chat_id='10000001',chat_type='private',owner_id='10000001'))
        self.assertFalse(callback_is_owner(sender_id='10000001',chat_id='-42',chat_type='group',owner_id='10000001'))
        self.assertTrue(callback_is_owner(sender_id='10000001',chat_id='10000001',chat_type='private',owner_id='10000001'))

    def test_changed_proposal_creates_one_new_notice(self):
        first=self.store.enqueue_notice(self.rid,self.pid)
        second=dict(self.proposal,proposal_id='b'*64)
        with self.store.transaction() as db:db.execute('INSERT INTO proposals(proposal_id,job_id,data) VALUES(?,?,?)',(second['proposal_id'],'fixture',json.dumps(second)))
        notice=self.store.enqueue_notice(self.rid,self.pid)
        self.assertNotEqual(first['notice_id'],notice['notice_id'])
        self.assertEqual(self.store.enqueue_notice(self.rid,second['proposal_id'])['notice_id'],notice['notice_id'])

    def test_details_separates_confidence_probability_and_coverage(self):
        from second_brain_mcp.triage_notifications import render_details
        details=render_details({'review_id':self.rid,'title':'Project'},self.metadata_proposal)
        self.assertIn('confidence 0.4',details);self.assertIn('selected probability 0.9',details);self.assertIn('100/100 bytes',details)

    def test_cli_send_receipt_without_redundant_ok_field(self):
        from second_brain_mcp.triage_notifications import send_owner_card
        def acknowledgement(argv,**kwargs):return subprocess.CompletedProcess(argv,0,json.dumps({'action':'send','channel':'telegram','payload':{'messageId':'43','chatId':'10000001'}}),'')
        card=self.render({'review_id':self.rid,'title':'Project'},self.metadata_proposal)
        self.assertEqual(send_owner_card(owner_id='10000001',card=card,runner=acknowledgement)['state'],'delivered')

    def test_legacy_routine_category_notice_is_cancelled_without_sending(self):
        p=dict(self.proposal,action='classify')
        with self.store.transaction() as db:db.execute('UPDATE proposals SET data=? WHERE proposal_id=?',(json.dumps(p),self.pid))
        self.store.enqueue_notice(self.rid,self.pid)
        self.drain(self.store,owner_id='10000001',runner=self.runner,now=self.now)
        self.assertEqual(self.calls,[])
        with self.store.connection() as db:self.assertEqual(db.execute('SELECT state FROM outbox').fetchone()[0],'cancelled')

    def test_entity_card_contains_decision_context_not_internal_routing_code(self):
        p=dict(self.metadata_proposal,action='membership',project_id='2'*36,project_name='Atlas',title='Storage choice',required_questions=['project'],excerpt='Atlas stores project state in SQLite.',alternatives=[{'label':'No project association','probability':.14}],decision={'answers':{'project':{'confidence':.82,'selected_probability':.86}}})
        card=self.render({'review_id':self.rid,'title':'Triage verification: Storage choice '+self.rid},p)
        self.assertIn('Atlas stores project state in SQLite',card['message'])
        self.assertIn('Atlas',card['message']);self.assertNotIn('82/100',card['message']);self.assertNotIn('86%',card['message'])
        self.assertIn('No project association',card['message'])
        self.assertNotIn('confidence_or_abstention',card['message']);self.assertNotIn(self.rid,card['message'])

    def test_conflict_card_shows_both_claims_and_never_offers_metadata_apply(self):
        p=dict(self.proposal,action='conflict_review',excerpt='Atlas uses SQLite.',other_excerpt='Atlas uses PostgreSQL.',target_path='wiki/other.md',reasons=['conflict'])
        card=self.render({'review_id':self.rid,'title':'Database conflict'},p)
        self.assertIn('SQLite',card['message']);self.assertIn('PostgreSQL',card['message'])
        self.assertIn('two claims',card['message'])
        values=[b['value'] for row in card['presentation']['blocks'] for b in row['buttons']]
        self.assertNotIn('review:apply:'+self.rid,values)

    def test_provider_failures_do_not_send_factual_review_cards(self):
        ids=[]
        for n in (2,3):
            rid=str(n)*16;pid=str(n)*64
            p=dict(self.proposal,proposal_id=pid,review_id=rid,action='operational_review',reasons=['provider_invalid_response'],recovery='Retry after recovery.')
            with self.store.transaction() as db:db.execute('INSERT INTO proposals(proposal_id,job_id,data) VALUES(?,?,?)',(pid,'failure-'+str(n),json.dumps(p)))
            with (self.root/'reviews/inbox.md').open('a') as f:f.write('\n## Failed note '+str(n)+'\n- Review ID: '+rid+'\n- Status: unresolved\n- Privacy: personal\n- Context: Retry.\n')
            self.store.enqueue_notice(rid,pid);ids.append(rid)
        self.drain(self.store,owner_id='10000001',runner=self.runner,now=self.now)
        self.drain(self.store,owner_id='10000001',runner=self.runner,now=self.now+timedelta(minutes=20))
        self.assertEqual(len(self.calls),0)

    def test_excerpt_never_leaks_changed_or_sensitive_source(self):
        from second_brain_mcp.triage_card_context import excerpt
        path='wiki/private.md';self.write(path,'---\nprivacy: sensitive\n---\nPrivate details.\n')
        self.assertNotIn('Private details',excerpt(self.root,path,{path:self.hash(path)}))
        self.write(path,'---\nprivacy: personal\n---\nChanged private text.\n')
        self.assertNotIn('Changed private text',excerpt(self.root,path,{path:'0'*64}))

    def test_three_meaningful_cards_per_review_cycle_not_per_timer_wake(self):
        for n in (2,3,4,5):
            rid=str(n)*16;pid=str(n)*64;p=dict(self.proposal,proposal_id=pid,review_id=rid)
            with self.store.transaction() as db:db.execute('INSERT INTO proposals(proposal_id,job_id,data) VALUES(?,?,?)',(pid,'entity-'+str(n),json.dumps(p)))
            with (self.root/'reviews/inbox.md').open('a') as f:f.write('\n## Entity '+str(n)+'\n- Review ID: '+rid+'\n- Status: unresolved\n- Privacy: personal\n- Context: Check entity.\n')
            self.store.set_state('owner_assessment:'+pid,{'routing_version':'jev-owner-consequential-v2','choice':'owner_judgment','confidence':.3,'selected_probability':.6,'pair_key':pid})
            self.store.enqueue_notice(rid,pid)
        self.store.set_state('last_review',{'completed_at':self.now.isoformat()})
        self.drain(self.store,owner_id='10000001',runner=self.runner,now=self.now)
        self.drain(self.store,owner_id='10000001',runner=self.runner,now=self.now+timedelta(minutes=20))
        self.assertEqual(len(self.calls),3)
        self.store.set_state('last_review',{'completed_at':(self.now+timedelta(days=3)).isoformat()})
        self.drain(self.store,owner_id='10000001',runner=self.runner,now=self.now+timedelta(days=3))
        self.assertEqual(len(self.calls),4)

    def test_validity_and_duplicate_cards_explain_judgment_and_no_apply(self):
        for action,reasons,context,expected in (
            ('classify',['stale_lifecycle'],{'lifecycle':{'valid_until':'2020-01-01'}},'2020'),
            ('exact_duplicate',['duplicate_not_proven'],{'target_path':'wiki/other.md','other_excerpt':'SQLite was chosen for Atlas.'},'possible duplicate')):
            card=self.render({'review_id':self.rid,'title':'Storage choice'},dict(self.proposal,action=action,reasons=reasons,excerpt='Atlas uses SQLite.',**context))
            self.assertIn(expected,card['message'])
            values=[b['value'] for row in card['presentation']['blocks'] for b in row['buttons']]
            self.assertNotIn('review:apply:'+self.rid,values)

    def test_later_opposite_pair_is_not_dispatched_again(self):
        from second_brain_mcp.project_catalog import canonical_json
        p=dict(self.proposal,action='conflict_review',target_path='wiki/other.md',reasons=['conflict'])
        with self.store.transaction() as db:db.execute('UPDATE proposals SET data=? WHERE proposal_id=?',(canonical_json(p),self.pid))
        record={'routing_version':'jev-owner-consequential-v2','choice':'owner_judgment','confidence':.3,'selected_probability':.6,'pair_key':'stable-evidence-pair'}
        self.store.set_state('owner_assessment:'+self.pid,record)
        self.store.enqueue_notice(self.rid,self.pid)
        self.drain(self.store,owner_id='10000001',runner=self.runner,now=self.now)
        self.assertEqual(len(self.calls),1)
        other_id='0'*64;rid='2'*16
        other=dict(p,proposal_id=other_id,review_id=rid,path='wiki/other.md',target_path='wiki/note.md')
        with self.store.transaction() as db:db.execute('INSERT INTO proposals(proposal_id,job_id,data) VALUES(?,?,?)',(other_id,'fixture-opposite',canonical_json(other)))
        self.store.set_state('owner_assessment:'+other_id,record)
        with (self.root/'reviews/inbox.md').open('a') as f:f.write('\n## Opposite comparison\n- Review ID: '+rid+'\n- Status: unresolved\n- Privacy: personal\n')
        self.store.enqueue_notice(rid,other_id)
        self.drain(self.store,owner_id='10000001',runner=self.runner,now=self.now+timedelta(minutes=1))
        self.assertEqual(len(self.calls),1)
        with self.store.connection() as db:self.assertEqual(db.execute('SELECT state FROM outbox WHERE review_id=?',(rid,)).fetchone()[0],'cancelled')

    def test_card_is_bounded_and_details_retain_full_excerpts_and_scores(self):
        from second_brain_mcp.triage_notifications import render_details
        evidence='Long exact supporting sentence. '*30
        p=dict(self.proposal,excerpt=evidence,other_excerpt='Other claim. '*60,alternatives=[{'label':'Another project','probability':.15}])
        review={'review_id':self.rid,'title':'Storage choice'}
        card=self.render(review,p)['message']
        self.assertLess(len(card),1200)
        self.assertIn('…',card)
        self.assertNotIn('selected-option probability',card)
        details=render_details(review,p)
        self.assertIn('confidence 0.4',details)
        self.assertIn('Another project',details)
        self.assertIn('Long exact supporting sentence',details)
        self.assertGreater(details.count('Long exact supporting sentence'),card.count('Long exact supporting sentence'))

    def test_missing_evidence_is_explicit_and_not_invented(self):
        card=self.render({'review_id':self.rid,'title':'Storage choice'},self.metadata_proposal)['message']
        self.assertIn('Open Details to inspect the source before deciding',card)
