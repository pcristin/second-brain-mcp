from triage_test_support import GitVaultTestCase
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.triage_apply import materialize_triage_review
from second_brain_mcp.project_catalog import canonical_json

class CleanupTests(GitVaultTestCase):
    def setUp(self):
        super().setUp();self.store=TriageStore(self.root)
        self.write('wiki/note.md','---\ntitle: Storage\nprivacy: personal\n---\nUse SQLite.\n')
        self.git('add','.');self.git('commit','-qm','note')
        self.proposal={'proposal_id':'a'*64,'job_id':'fixture','action':'classify','title':'Storage','category':'project_context','path':'wiki/note.md','active':True,'eligible':False,'reasons':['confidence_or_abstention'],'source_hashes':{'wiki/note.md':self.hash('wiki/note.md')}}
        with self.store.transaction() as db:db.execute('INSERT INTO proposals(proposal_id,job_id,data) VALUES(?,?,?)',('a'*64,'fixture',canonical_json(self.proposal)))
        self.rid=materialize_triage_review(self.vault,['a'*64],'fixture')['review_id']
        self.store.enqueue_notice(self.rid,'a'*64)

    def test_routine_cleanup_preserves_fact_and_audit_and_is_replayable(self):
        from second_brain_mcp.triage_review_cleanup import retire_routine_reviews
        before=(self.root/'wiki/note.md').read_bytes()
        result=retire_routine_reviews(self.vault,self.store,operation_id='routine-cleanup')
        self.assertEqual(result['retired_proposals'],1)
        self.assertEqual(result['closed_reviews'],1)
        self.assertEqual((self.root/'wiki/note.md').read_bytes(),before)
        self.assertFalse(self.store.get_proposals(['a'*64])[0]['active'])
        self.assertNotIn(self.rid,(self.root/'reviews/inbox.md').read_text())
        self.assertIn(self.rid,(self.root/'reviews/resolved.md').read_text())
        head=self.git('rev-parse','HEAD')
        retire_routine_reviews(self.vault,self.store,operation_id='routine-cleanup')
        self.assertEqual(head,self.git('rev-parse','HEAD'))
        with self.store.connection() as db:self.assertEqual(db.execute('SELECT state FROM outbox').fetchone()[0],'cancelled')

    def test_human_edited_or_original_review_is_never_closed(self):
        from second_brain_mcp.triage_review_cleanup import retire_routine_reviews
        inbox=self.root/'reviews/inbox.md';inbox.write_text(inbox.read_text().replace('Verify stored taxonomy','Human-edited taxonomy'))
        before=inbox.read_bytes()
        retire_routine_reviews(self.vault,self.store,operation_id='changed-cleanup')
        self.assertEqual(before,inbox.read_bytes())

    def test_appended_review_boundary_newlines_do_not_prevent_cleanup(self):
        from second_brain_mcp.triage_review_cleanup import retire_routine_reviews
        inbox=self.root/'reviews/inbox.md'
        inbox.write_text(inbox.read_text().rstrip('\n')+'\n\n\n## Human review\n- Status: unresolved\nHuman question.\n')
        self.git('add','reviews/inbox.md');self.git('commit','-qm','append review')
        result=retire_routine_reviews(self.vault,self.store,operation_id='boundary-cleanup')
        self.assertEqual(result['closed_reviews'],1)
        self.assertIn('Human question.',inbox.read_text())

    def test_reassessment_closes_generated_task_and_requeues_without_changing_facts(self):
        from second_brain_mcp.triage_review_cleanup import retire_routine_reviews
        before=(self.root/'wiki/note.md').read_bytes()
        with self.store.transaction() as db:
            db.execute("INSERT INTO jobs(job_id,data,state,lane,created) VALUES(?,?,'pending_review','backlog',0)",
                       ('fixture',canonical_json({'review_id':self.rid,'reason':'provider_invalid_response','passage_results':{},'attempt_count':1})))
        result=retire_routine_reviews(self.vault,self.store,operation_id='reassess',reassess=True)
        self.assertEqual(result['requeued_jobs'],1)
        job=self.store.jobs()[0]
        self.assertEqual(job['state'],'ready')
        self.assertEqual(job['review_id'],'')
        self.assertEqual((self.root/'wiki/note.md').read_bytes(),before)
        self.assertNotIn(self.rid,(self.root/'reviews/inbox.md').read_text())
        self.assertIn('reassessment',(self.root/'reviews/resolved.md').read_text())
        self.assertEqual(retire_routine_reviews(self.vault,self.store,operation_id='reassess',reassess=True)['requeued_jobs'],0)
        new={**self.proposal,'proposal_id':'b'*64,'review_id':''}
        with self.store.transaction() as db:
            db.execute('INSERT INTO proposals(proposal_id,job_id,data) VALUES(?,?,?)',('b'*64,'fixture',canonical_json(new)))
        new_rid=materialize_triage_review(self.vault,['b'*64],'fixture')['review_id']
        self.assertNotEqual(new_rid,self.rid)

    def test_mixed_review_keeps_entity_and_new_notice(self):
        from second_brain_mcp.triage_review_cleanup import retire_routine_reviews
        p={**self.proposal,'proposal_id':'b'*64,'action':'conflict_review','target_path':'wiki/current.md','project_id':'atlas','review_id':self.rid,'required_questions':['project'],'decision':{'answers':{'project':{'confidence':.4,'selected_probability':.6}}}}
        with self.store.transaction() as db:db.execute('INSERT INTO proposals(proposal_id,job_id,data) VALUES(?,?,?)',('b'*64,'fixture',canonical_json(p)))
        self.store.set_state('owner_assessment:'+'b'*64,{'routing_version':'jev-owner-consequential-v2','choice':'owner_judgment','confidence':.3,'selected_probability':.6})
        self.store.set_state('review_binding:'+'b'*64,self.store.get_state('review_binding:'+'a'*64))
        self.store.enqueue_notice(self.rid,'b'*64)
        before=(self.root/'reviews/inbox.md').read_bytes()
        result=retire_routine_reviews(self.vault,self.store,operation_id='mixed-cleanup')
        self.assertEqual(result['closed_reviews'],0)
        self.assertEqual(before,(self.root/'reviews/inbox.md').read_bytes())
        self.assertTrue(self.store.get_proposals(['b'*64])[0]['active'])
        with self.store.connection() as db:
            notices=[dict(r) for r in db.execute("SELECT * FROM outbox WHERE state='ready'")]
        self.assertEqual(len(notices),1)
        self.assertEqual(__import__('json').loads(notices[0]['data'])['proposal_ids'],['b'*64])

    def test_recovery_discovers_new_generated_reviews_without_a_wiki_edit(self):
        from second_brain_mcp.triage_recovery import run_recovery
        from second_brain_mcp.triage_apply import materialize_triage_review
        from second_brain_mcp.triage_config import TriageConfig
        from datetime import datetime,timezone
        from test_triage_policy import ChoiceFixture
        object.__setattr__(self.vault,'triage_config',TriageConfig(enabled=True,mode='automatic'))
        now=datetime.now(timezone.utc)
        run_recovery(self.vault,self.store,ChoiceFixture(),now=now)
        new=dict(self.proposal,proposal_id='c'*64,job_id='fixture-new',review_id='')
        with self.store.transaction() as db:db.execute('INSERT INTO proposals(proposal_id,job_id,data) VALUES(?,?,?)',('c'*64,'fixture-new',canonical_json(new)))
        rid=materialize_triage_review(self.vault,['c'*64],'fixture-new')['review_id']
        run_recovery(self.vault,self.store,ChoiceFixture(),now=now)
        self.assertNotIn(rid,(self.root/'reviews/inbox.md').read_text())
        self.assertFalse(self.store.get_proposals(['c'*64])[0]['active'])

    def test_recovery_preserves_concurrent_edit_and_continues_next_cycle(self):
        from second_brain_mcp.triage_recovery import run_recovery
        from second_brain_mcp.triage_config import TriageConfig
        from datetime import datetime,timezone
        from test_triage_policy import ChoiceFixture
        from unittest.mock import patch
        object.__setattr__(self.vault,'triage_config',TriageConfig(enabled=True,mode='automatic'))
        original=self.store.set_state
        def edit_after_plan(key,value):
            original(key,value)
            if key.startswith('routine_cleanup:'):
                inbox=self.root/'reviews/inbox.md';inbox.write_text(inbox.read_text()+'\nHuman clarification.\n')
                self.git('add','reviews/inbox.md');self.git('commit','-qm','concurrent owner edit')
        now=datetime.now(timezone.utc)
        with patch.object(self.store,'set_state',edit_after_plan):
            result=run_recovery(self.vault,self.store,ChoiceFixture(),now=now)
        self.assertEqual(result['outcomes']['cleanup_deferred'],1)
        run_recovery(self.vault,self.store,ChoiceFixture(),now=now)
        self.assertIn('Human clarification.',(self.root/'reviews/inbox.md').read_text())
