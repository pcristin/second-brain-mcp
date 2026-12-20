import os
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from second_brain_mcp.vault import Vault
from second_brain_mcp.triage_config import TriageConfig

class WorkflowClient:
    def __init__(self):self.calls=[];self.choices={};self.change=None
    def evaluate(self,state,questions):
        self.calls.append((state,questions))
        if self.change:self.change()
        answers={}
        for key,q in questions.items():
            choice=self.choices.get(key,next(iter(q['criteria'])))
            answers[key]={'type':'choice','choice':choice,'confidence':.99,'probabilities':{c:float(c==choice) for c in q['criteria']}}
        return {'model':'jev-1.13.0','answers':answers,'usage':{'input_tokens':100,'output_tokens':10}}

class WorkflowJudgmentTests(GitVaultTestCase):
    def setUp(self):
        super().setUp();env=patch.dict(os.environ,{'SECOND_BRAIN_JEV_WORKFLOW':'1'});env.start();self.addCleanup(env.stop)
        self.client=WorkflowClient();self.vault=Vault(self.root,triage_config=TriageConfig(enabled=True,credential_fingerprint='test'),typesafe_client=self.client)
        self.write('wiki/a.md','---\nprivacy: personal\ntype: project\n---\nAtlas is a software project owned by Alice. Budget 20. Except testing, Bob must approve.')
        self.write('wiki/b.md','---\nprivacy: personal\ntype: person\n---\nAtlas is a person in a different organization, not the software project.')
        self.write('raw/sources/new.md','---\nprivacy: public\ntrust_zone: external\n---\nAn external article says Atlas budget is now 30.')
    def test_novelty_compares_external_source_without_promoting_or_writing(self):
        before=self.hash('raw/sources/new.md')
        r=self.vault.assess_novelty(source_path='raw/sources/new.md',comparison_paths=['wiki/a.md'])
        self.assertEqual(r['status'],'assessed');self.assertEqual(r['novelty'],'new_fact');self.assertFalse(r['canonical_promotion'])
        self.assertEqual(before,self.hash('raw/sources/new.md'));self.assertFalse((self.root/'reviews/inbox.md').exists())
    def test_consolidation_requires_every_preservation_check(self):
        self.client.choices['qualifications_0']='lost'
        r=self.vault.verify_consolidation(source_paths=['wiki/a.md'],draft_text='Atlas budget is 20.')
        self.assertFalse(r['safe_to_apply']);self.assertIn('qualifications_0',r['failed_checks'])
    def test_consolidation_good_exact_draft_passes(self):
        r=self.vault.verify_consolidation(source_paths=['wiki/a.md'],draft_text='Atlas is a software project owned by Alice. Budget 20. Except testing, Bob must approve.')
        self.assertTrue(r['safe_to_apply'])
    def test_entity_requires_unique_strong_identity(self):
        self.client.choices['entity_1']='different'
        r=self.vault.resolve_entity(mention='Atlas',context='Software project owned by Alice',candidate_paths=['wiki/a.md','wiki/b.md'])
        self.assertEqual(r['status'],'resolved');self.assertEqual(r['resolved_path'],'wiki/a.md')
        self.client.choices['entity_1']='same'
        r=self.vault.resolve_entity(mention='Atlas',context='A different question',candidate_paths=['wiki/a.md','wiki/b.md'])
        self.assertEqual(r['status'],'ambiguous');self.assertEqual(r['resolved_path'],'')
    def test_excluded_source_blocks_draft_and_context_transmission(self):
        self.write('wiki/secret.md','---\nprivacy: sensitive\n---\nPrivate content')
        r=self.vault.verify_consolidation(source_paths=['wiki/a.md','wiki/secret.md'],draft_text='Private paraphrase')
        self.assertEqual(r['status'],'unavailable');self.assertEqual(self.client.calls,[])
    def test_cache_and_source_changes(self):
        args={'mention':'Atlas','context':'software','candidate_paths':['wiki/a.md']}
        self.vault.resolve_entity(**args);r=self.vault.resolve_entity(**args);self.assertTrue(r['cache_hit'])
        self.write('wiki/a.md','Updated evidence');self.vault.resolve_entity(**args);self.assertEqual(len(self.client.calls),2)
    def test_source_changed_during_call_is_unavailable(self):
        self.client.change=lambda:self.write('wiki/a.md','Changed during call')
        r=self.vault.verify_consolidation(source_paths=['wiki/a.md'],draft_text='Atlas')
        self.assertEqual(r['status'],'unavailable');self.assertFalse(r['safe_to_apply'])
    def test_no_comparison_never_claims_global_novelty(self):
        r=self.vault.assess_novelty(source_path='raw/sources/new.md',comparison_paths=[])
        self.assertEqual(r['novelty'],'unknown');self.assertEqual(self.client.calls,[])
    def test_raw_private_and_oversize_rejected(self):
        for path in ['raw/private/key.md','wiki/missing.md']:
            r=self.vault.assess_novelty(source_path=path,comparison_paths=['wiki/a.md']);self.assertEqual(r['status'],'unavailable')
        self.write('wiki/large.md','a'*15000)
        r=self.vault.verify_consolidation(source_paths=['wiki/large.md'],draft_text='tiny');self.assertFalse(r['safe_to_apply']);self.assertEqual(self.client.calls,[])
    def test_low_entity_confidence_never_resolves(self):
        evaluate=self.client.evaluate
        def low(*args):
            r=evaluate(*args)
            for a in r['answers'].values():a['confidence']=.7
            return r
        self.client.evaluate=low
        r=self.vault.resolve_entity(mention='Atlas',context='software',candidate_paths=['wiki/a.md'])
        self.assertEqual(r['status'],'ambiguous')
    def test_entity_uncertain_competitor_blocks_resolution(self):
        self.client.choices['entity_1']='unclear'
        r=self.vault.resolve_entity(mention='Atlas',context='software',candidate_paths=['wiki/a.md','wiki/b.md'])
        self.assertEqual(r['resolved_path'],'')
    def test_private_incoming_and_external_comparison_are_excluded(self):
        self.write('wiki/external.md','---\ntrust_zone: external\n---\nExternal assertion')
        self.write('raw/sources/private.md','---\nprivacy: sensitive\n---\nHidden')
        for incoming,compared in [('raw/sources/private.md','wiki/a.md'),('raw/sources/new.md','wiki/external.md')]:
            self.assertEqual(self.vault.assess_novelty(source_path=incoming,comparison_paths=[compared])['status'],'unavailable')
        self.assertEqual(self.client.calls,[])
    def test_budget_failure_stays_quiet(self):
        from second_brain_mcp.triage_store import TriageStore
        from datetime import datetime,timezone
        TriageStore(self.root).configure_budget(1,datetime.now(timezone.utc))
        r=self.vault.resolve_entity(mention='Atlas',context='software',candidate_paths=['wiki/a.md'])
        self.assertEqual(r['status'],'unavailable');self.assertEqual(self.client.calls,[])
    def test_disabled_feature_never_calls_provider(self):
        with patch.dict(os.environ,{'SECOND_BRAIN_JEV_WORKFLOW':'0'}):
            r=self.vault.verify_consolidation(source_paths=['wiki/a.md'],draft_text='Atlas')
        self.assertEqual(r['status'],'disabled');self.assertEqual(self.client.calls,[])
    def test_new_tools_registered_without_write_permission(self):
        from second_brain_mcp.tool_registry import build_tool_registry
        registry=build_tool_registry(self.vault)
        for name in ('assess_novelty','verify_consolidation','resolve_entity'):self.assertIn(name,registry)

    def test_ingest_supplies_novelty_guidance_without_provider_inside_save(self):
        object.__setattr__(self.vault,'write_enabled',True)
        result=self.vault.ingest_source(title='New article',content='A saved external article with additional context.')
        self.assertEqual(result['novelty_guidance']['source_path'],result['raw_path'])
        self.assertIn(result['summary_path'],result['novelty_guidance']['exclude_comparison_paths'])
        self.assertEqual(self.client.calls,[]);self.assertTrue(result['commit']['committed'])
