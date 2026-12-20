import importlib.util
from datetime import datetime,timezone
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from test_triage_policy import ChoiceFixture

class ApplyTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.triage_apply'),'triage applicator missing')
        from second_brain_mcp.vault import Vault
        from second_brain_mcp.triage_config import TriageConfig
        from second_brain_mcp.triage_store import TriageStore
        from second_brain_mcp.triage_evidence import build_triage_bundle
        from second_brain_mcp.triage_policy import classify_bundle,evaluate_eligibility,build_proposals
        self.vault=Vault(self.root,write_enabled=True,triage_config=TriageConfig(enabled=True,mode='automatic'))
        self.project=self.vault.register_project(name='Atlas',operation_id='atlas',expected_hashes={})['project']
        self.path='wiki/note.md'
        self.write(self.path,'---\ntitle: Choice\ntype: decision\nprivacy: personal\ntrust_zone: canonical\n---\nAtlas uses SQLite.\n')
        self.git('add',self.path);self.git('commit','-qm','note')
        self.original=(self.root/self.path).read_bytes()
        self.store=TriageStore(self.root)
        self.profile={'model':'jev-1.13.0','policy_version':'jev-project-v2','cases':50,'eligible':20,'incorrect_auto':0,'valid':True}
        self.store.set_state('validation',self.profile)
        bundle=build_triage_bundle(self.vault,self.path)
        job=self.store.prepare(bundle,self.git('rev-parse','HEAD'));self.store.activate(job['job_id'],self.git('rev-parse','HEAD'))
        job=self.store.lease(now=datetime.now(timezone.utc),worker_id='fixture',limit=1)[0]
        decision=classify_bundle(ChoiceFixture(project=self.project['project_id']),bundle,reserve_request=lambda *a:True,settle_request=lambda *a:None,max_requests=100)['decision']
        self.proposals=build_proposals(job,bundle,decision,evaluate_eligibility(decision,bundle,self.profile))
        self.ids=self.store.put_proposals(job['job_id'],job['lease_token'],self.proposals)
        self.job=job

    def apply(self,ids=None,op='classification',mode='automatic',review_id=''):
        from second_brain_mcp.triage_apply import apply_triage_proposals
        return apply_triage_proposals(self.vault,ids or self.ids,op,mode=mode,review_id=review_id)

    def test_category_and_membership_apply_in_one_operation(self):
        from second_brain_mcp.frontmatter import parse_frontmatter,strip_frontmatter
        before=int(self.git('rev-list','--count','HEAD'))
        result=self.apply()
        self.assertEqual(int(self.git('rev-list','--count','HEAD')),before+1)
        after=(self.root/self.path).read_text();metadata=parse_frontmatter(after)
        self.assertEqual(metadata['triage_category'],'durable_decision')
        self.assertIn(self.project['project_id'],metadata['project_memberships_json'])
        self.assertEqual(strip_frontmatter(after),strip_frontmatter(self.original.decode()))
        self.assertEqual(metadata['trust_zone'],'canonical');self.assertEqual(metadata['type'],'decision')
        self.assertEqual(set(result['proposal_ids']),set(self.ids))

    def test_worker_metadata_refreshes_local_index_without_openai(self):
        import os
        import sqlite3
        self.vault.rebuild_retrieval_index()
        self.assertFalse(self.vault.openai_enabled)
        with patch.dict(os.environ, {'SECOND_BRAIN_AUTO_EMBEDDINGS':'openai'}):
            result=self.apply()
        self.assertTrue(result['commit']['committed'])
        with sqlite3.connect(self.vault._retrieval_db_path()) as conn:
            self.assertTrue(self.vault._retrieval_index_is_fresh(conn))
        # A separate reader must see the persisted projection too.
        from second_brain_mcp.vault import Vault
        reader=Vault(self.root)
        with sqlite3.connect(reader._retrieval_db_path()) as conn:
            self.assertTrue(reader._retrieval_index_is_fresh(conn))

    def test_index_refresh_failure_does_not_undo_committed_metadata(self):
        from second_brain_mcp.index_management import IndexManagementService
        self.vault.rebuild_retrieval_index()
        with patch.object(IndexManagementService,'ensure_fresh',side_effect=OSError('disk failure')):
            result=self.apply()
        self.assertTrue(result['commit']['committed'])
        self.assertIn('triage_category: durable_decision',(self.root/self.path).read_text())

    def test_replay_and_undo(self):
        first=self.apply();before=self.git('rev-list','--count','HEAD')
        self.assertTrue(self.apply()['already_applied']);self.assertEqual(self.git('rev-list','--count','HEAD'),before)
        self.vault.undo_memory_operation(operation_id='classification',undo_id='undo-classification',reason='Owner undo')
        self.assertEqual((self.root/self.path).read_bytes(),self.original)

    def test_stale_source_candidate_or_catalog_rejects_before_write(self):
        self.write(self.path,self.original+b'changed')
        with self.assertRaisesRegex(ValueError,'stale_source'):self.apply()
        self.assertEqual((self.root/self.path).read_bytes(),self.original+b'changed')
        self.write(self.path,self.original)
        definition=self.project['path'];self.write(definition,(self.root/definition).read_bytes()+b'changed')
        with self.assertRaisesRegex(ValueError,'stale_catalog'):self.apply()
        self.assertEqual((self.root/self.path).read_bytes(),self.original)

    def test_unrelated_staging_preserved(self):
        self.write('wiki/unrelated.md','# Unrelated\n');self.git('add','wiki/unrelated.md')
        self.apply();self.assertIn('wiki/unrelated.md',self.git('diff','--cached','--name-only'))

    def test_stale_candidate_rejects_before_write(self):
        from second_brain_mcp.triage_evidence import build_triage_bundle
        from second_brain_mcp.triage_policy import classify_bundle,evaluate_eligibility,build_proposals
        self.write('wiki/candidate.md',self.original)
        self.original=self.original+b'Additional owner context.\n';self.write(self.path,self.original)
        self.git('add','wiki/candidate.md',self.path);self.git('commit','-qm','candidate')
        bundle=build_triage_bundle(self.vault,self.path)
        job=self.store.prepare(bundle,self.git('rev-parse','HEAD'));self.store.activate(job['job_id'],self.git('rev-parse','HEAD'))
        job=self.store.lease(now=datetime.now(timezone.utc),worker_id='candidate',limit=1)[0]
        decision=classify_bundle(ChoiceFixture(),bundle,reserve_request=lambda *a:True,settle_request=lambda *a:None,max_requests=100)['decision']
        ids=self.store.put_proposals(job['job_id'],job['lease_token'],build_proposals(job,bundle,decision,evaluate_eligibility(decision,bundle,self.profile)))
        self.write('wiki/candidate.md',self.original+b'changed')
        with self.assertRaisesRegex(ValueError,'stale_candidate'):self.apply(ids=ids)
        self.assertEqual((self.root/self.path).read_bytes(),self.original)

    def test_private_protected_and_source_prose_are_never_written(self):
        for replacement in (b'privacy: private',b'trust_zone: protected'):
            self.write(self.path,self.original.replace(b'privacy: personal' if replacement.startswith(b'privacy') else b'trust_zone: canonical',replacement))
            before=(self.root/self.path).read_bytes()
            with self.assertRaisesRegex(ValueError,'stale_source'):self.apply()
            self.assertEqual((self.root/self.path).read_bytes(),before)

    def test_already_resolved_review_rejects_apply(self):
        from second_brain_mcp.triage_apply import materialize_triage_review
        rid=materialize_triage_review(self.vault,self.ids,self.job['job_id'])['review_id']
        path='reviews/inbox.md';self.write(path,(self.root/path).read_bytes().replace(b'Status: unresolved',b'Status: resolved'))
        with self.assertRaisesRegex(ValueError,'stale_review'):self.apply(mode='reviewed',review_id=rid)
        self.assertEqual((self.root/self.path).read_bytes(),self.original)

    def test_postcommit_crash_replay_recovers_ownership(self):
        from second_brain_mcp.triage_evidence import input_fingerprint,owned_metadata_for
        with patch.object(type(self.store),'transaction',side_effect=OSError('ledger unavailable')):
            with self.assertRaisesRegex(OSError,'ledger unavailable'):self.apply()
        result=self.apply()
        self.assertTrue(result['already_applied'])
        self.assertEqual(input_fingerprint((self.root/self.path).read_bytes(),owned_metadata=owned_metadata_for(self.root,self.path)),input_fingerprint(self.original))

    def test_review_apply_requires_exact_active_binding(self):
        from second_brain_mcp.triage_apply import materialize_triage_review
        materialized=materialize_triage_review(self.vault,self.ids,self.job['job_id'])
        rid=materialized['review_id']
        with self.assertRaisesRegex(ValueError,'review_binding'):self.apply(mode='reviewed')
        with self.assertRaisesRegex(ValueError,'review_binding'):self.apply(mode='reviewed',review_id='0'*16)
        result=self.apply(mode='reviewed',review_id=rid)
        self.assertEqual(result['review_id'],rid)

    def test_disabled_and_unvalidated_do_not_auto_apply(self):
        self.store.set_state('validation',{})
        with self.assertRaisesRegex(ValueError,'ineligible'):self.apply()
        self.assertEqual((self.root/self.path).read_bytes(),self.original)

    def test_fault_after_replace_recovers_without_partial_metadata(self):
        from second_brain_mcp.memory_operations import recover_operations
        class Crash(BaseException):pass
        def crash(point):
            if point=='after_replace:'+self.path:raise Crash('crash')
        with patch('second_brain_mcp.memory_operations._fault_point',side_effect=crash):
            with self.assertRaisesRegex(Crash,'crash'):self.apply()
        recover_operations(self.root)
        self.assertEqual((self.root/self.path).read_bytes(),self.original)
        self.apply(op='after-recovery')

    def test_proven_exact_duplicate_resolves_only_bound_review(self):
        from second_brain_mcp.triage_evidence import build_triage_bundle
        from second_brain_mcp.triage_policy import classify_bundle,evaluate_eligibility,build_proposals
        from second_brain_mcp.triage_apply import materialize_triage_review
        raw=self.original.replace(b'privacy: personal',b'privacy: personal\nstatus: done')
        self.write(self.path,raw);self.write('wiki/handled.md',raw)
        self.git('add',self.path,'wiki/handled.md');self.git('commit','-qm','handled evidence')
        bundle=build_triage_bundle(self.vault,self.path)
        job=self.store.prepare(bundle,self.git('rev-parse','HEAD'));self.store.activate(job['job_id'],self.git('rev-parse','HEAD'))
        job=self.store.lease(now=datetime.now(timezone.utc),worker_id='duplicate',limit=1)[0]
        decision=classify_bundle(ChoiceFixture(relationship='duplicate'),bundle,reserve_request=lambda *a:True,settle_request=lambda *a:None,max_requests=100)['decision']
        proposals=[p for p in build_proposals(job,bundle,decision,evaluate_eligibility(decision,bundle,self.profile)) if p['action']=='exact_duplicate']
        self.assertTrue(proposals[0]['eligible'])
        ids=self.store.put_proposals(job['job_id'],job['lease_token'],proposals)
        rid=materialize_triage_review(self.vault,ids,job['job_id'])['review_id']
        result=self.apply(ids=ids,op='deduplicate')
        self.assertEqual((self.root/self.path).read_bytes(),raw)
        self.assertEqual((self.root/'wiki/handled.md').read_bytes(),raw)
        self.assertIn('- Status: resolved',(self.root/'reviews/inbox.md').read_text())
        self.assertIn(rid,(self.root/'reviews/resolved.md').read_text())
        self.assertTrue(result['commit']['committed'])

    def test_lease_cannot_be_reassigned_during_canonical_apply(self):
        import sqlite3
        from datetime import timedelta
        from second_brain_mcp import triage_apply
        replacement=[];original_check=triage_apply._check
        def concurrent_check(*args):
            try:replacement.extend(self.store.lease(now=datetime.now(timezone.utc)+timedelta(seconds=121),worker_id='replacement',limit=1))
            except sqlite3.OperationalError:pass  # Exclusive fencing blocks reassignment.
            return original_check(*args)
        with patch.object(triage_apply,'_check',side_effect=concurrent_check):
            triage_apply.apply_triage_proposals(self.vault,self.ids,'lease-fenced',mode='automatic',lease=(self.job['job_id'],self.job['lease_token']))
        self.assertEqual(replacement,[])

    def test_partial_review_apply_keeps_remaining_compatible(self):
        from second_brain_mcp.triage_apply import materialize_triage_review
        rid=materialize_triage_review(self.vault,self.ids,self.job['job_id'])['review_id']
        self.apply(ids=self.ids[:1],op='first-reviewed',mode='reviewed',review_id=rid)
        result=self.apply(ids=self.ids[1:],op='second-reviewed',mode='reviewed',review_id=rid)
        self.assertTrue(result['commit']['committed'])
        self.assertIn('- Status: resolved',(self.root/'reviews/inbox.md').read_text())

    def test_full_review_apply_completes_generated_review_and_job(self):
        from second_brain_mcp.triage_apply import materialize_triage_review
        rid=materialize_triage_review(self.vault,self.ids,self.job['job_id'])['review_id']
        self.store.finish(self.job['job_id'],self.job['lease_token'],state='pending_review')
        self.apply(mode='reviewed',review_id=rid)
        self.assertIn('- Status: resolved',(self.root/'reviews/inbox.md').read_text())
        self.assertEqual(self.store.status()['pending_verification'],0)

    def test_catalog_reference_hash_ignores_verified_owned_metadata(self):
        from second_brain_mcp.project_catalog import load_project_catalog
        self.vault.register_project(name='Reference project',operation_id='reference-project',expected_hashes={self.path:self.hash(self.path)},definition_paths=[self.path])
        catalog_before=load_project_catalog(self.root)['catalog_sha256']
        # Rebuild proposals under the changed, explicitly registered catalog.
        from second_brain_mcp.triage_evidence import build_triage_bundle
        from second_brain_mcp.triage_policy import classify_bundle,evaluate_eligibility,build_proposals
        bundle=build_triage_bundle(self.vault,self.path)
        decision=classify_bundle(ChoiceFixture(),bundle,reserve_request=lambda *a:True,settle_request=lambda *a:None,max_requests=100)['decision']
        ids=self.store.put_proposals(self.job['job_id'],self.job['lease_token'],build_proposals(self.job,bundle,decision,evaluate_eligibility(decision,bundle,self.profile)))
        self.apply(ids=ids,op='referenced-metadata')
        self.assertEqual(load_project_catalog(self.root)['catalog_sha256'],catalog_before)
        self.write(self.path,(self.root/self.path).read_bytes()+b'Owner changed the facts.\n')
        self.assertNotEqual(load_project_catalog(self.root)['catalog_sha256'],catalog_before)

    def test_successful_membership_retires_redundant_preview_action(self):
        import copy
        from second_brain_mcp.triage_apply import materialize_triage_review
        from second_brain_mcp.project_catalog import canonical_json,sha256
        membership=next(p for p in self.proposals if p['action']=='membership')
        redundant=copy.deepcopy(membership);redundant['eligible']=False;redundant['required_questions']=['secondary_'+self.project['project_id']];redundant['reasons']=['confidence_or_abstention']
        redundant['proposal_id']=sha256(canonical_json(redundant).encode())
        extra=self.store.put_proposals(self.job['job_id'],self.job['lease_token'],[redundant])
        rid=materialize_triage_review(self.vault,self.ids+extra,self.job['job_id'])['review_id']
        self.apply(mode='reviewed',review_id=rid)
        self.assertFalse(self.store.get_proposals(extra)[0]['active'])
        self.assertIn('- Status: resolved',(self.root/'reviews/inbox.md').read_text())
