"""Material final-review regressions for controlled catalog rollout safety."""
import unittest
from test_controlled_taxonomy_evidence import response
from second_brain_mcp.taxonomy_evaluation import evaluate_case,summarize_evaluation


class ScoringSafetyTests(unittest.TestCase):
    def test_unsupported_tag_only_row_blocks_profile_with_many_eligible_correct_rows(self):
        class Client:
            model='jev-1.14.0'
            def evaluate(self,state,questions):
                positives={k for k,q in questions.items() if q['instructions'].get('tag')=='deployment'}
                return {**response(questions,positives),'model':self.model,'usage':{'input_tokens':1}}
        wrong=evaluate_case(Client(),{'id':'tag-only','title':'Deployment','text':'Deployment','categories':[], 'allowed_tags':[]})
        correct={'eligible':True,'correct':True,'incorrect_labels':False,'coverage':{'complete':True},'categories':['work'],'tags':[]}
        report=summarize_evaluation([correct]*49+[wrong],Client.model)
        self.assertEqual(report['eligible'],49);self.assertEqual(report['incorrect_auto'],1)
        self.assertFalse(report['valid']);self.assertEqual(report['tag_only'],1)
        self.assertEqual(report['category_abstentions'],1);self.assertEqual(report['full_abstentions'],0)

    def test_missing_affirmative_coverage_cannot_issue_new_validation_profile(self):
        rows=[{'eligible':True,'correct':True,'incorrect_labels':False}]*50
        report=summarize_evaluation(rows,'jev-1.14.0')
        self.assertFalse(report['valid']);self.assertFalse(report['complete'])

class TransactionPreflightTests(unittest.TestCase):
    def setUp(self):
        from test_catalog_normalization import NormalizationTests
        fixture=NormalizationTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        self.fixture=fixture;self.root=fixture.root
        (self.root/'wiki/second.md').write_bytes(fixture.before.encode())
        fixture.git('add','.');fixture.git('commit','-qm','second')
        self.manifest=fixture.manifest(batch_size=1)

    def test_staged_later_batch_aborts_without_first_mutation(self):
        from second_brain_mcp.catalog_normalization import apply_wiki_normalization
        second=self.root/'wiki/second.md';second.write_bytes(second.read_bytes()+b'change')
        self.fixture.git('add','wiki/second.md');second.write_bytes(self.fixture.before.encode())
        with self.assertRaises(ValueError):apply_wiki_normalization(self.root,self.manifest)
        self.assertEqual((self.root/'wiki/page.md').read_bytes(),self.fixture.before.encode())

    def test_stale_earlier_undo_target_aborts_without_restoring_later_page(self):
        from second_brain_mcp.catalog_normalization import apply_wiki_normalization,undo_wiki_normalization
        apply_wiki_normalization(self.root,self.manifest)
        second=(self.root/'wiki/second.md').read_bytes()
        (self.root/'wiki/page.md').write_text('changed since apply')
        with self.assertRaises(ValueError):undo_wiki_normalization(self.root,self.manifest)
        self.assertEqual((self.root/'wiki/second.md').read_bytes(),second)

class OwnershipSafetyTests(unittest.TestCase):
    def test_empty_owned_decision_never_rewrites_existing_ownership(self):
        from test_catalog_normalization import NormalizationTests
        from second_brain_mcp.triage_store import TriageStore
        from second_brain_mcp.catalog_normalization import apply_wiki_normalization
        import sqlite3
        fixture=NormalizationTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        store=TriageStore(fixture.root);store.set_state('owned_metadata:wiki/page.md',{'unrelated':'concurrent value'})
        with sqlite3.connect(store.path) as db:
            db.executescript('CREATE TABLE updates(n); INSERT INTO updates VALUES(0); CREATE TRIGGER track AFTER UPDATE ON state BEGIN UPDATE updates SET n=n+1; END;')
        apply_wiki_normalization(fixture.root,fixture.manifest())
        with sqlite3.connect(store.path) as db:self.assertEqual(db.execute('SELECT n FROM updates').fetchone()[0],0)
        self.assertEqual(store.get_state('owned_metadata:wiki/page.md',{}),{'unrelated':'concurrent value'})

class ArtifactCollisionTests(unittest.TestCase):
    def test_apply_manifest_output_collision_rejected_before_vault_write(self):
        from test_catalog_normalization import NormalizationTests
        from second_brain_mcp.catalog_normalization import seal
        from second_brain_mcp.catalog_capture_normalization import plan_capture_normalization
        from second_brain_mcp.catalog_cli import main
        import json
        fixture=NormalizationTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        root=fixture.root;wiki=fixture.manifest()
        manifest=seal({'kind':'catalog-legacy-normalization','root':str(root),'version':wiki['version'],
                       'catalog_sha256':wiki['catalog_sha256'],'wiki':wiki,'captures':plan_capture_normalization(root)})
        plan=root/'plan.json';plan.write_text(json.dumps(manifest));before=plan.read_bytes()
        with self.assertRaises(ValueError):main(['apply','--manifest',str(plan),'--backup',str(root/'backup'), '--output',str(plan)])
        self.assertEqual(plan.read_bytes(),before)
        self.assertEqual((root/'wiki/page.md').read_bytes(),fixture.before.encode())

    def test_actual_gold_output_collision_rejected_before_provider_creation(self):
        from pathlib import Path
        import tempfile,json,sys
        from unittest.mock import patch
        from scripts.evaluate_memory_taxonomy import main
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);gold=root/'gold.json';gold.write_text('[]')
            argv=['evaluate','--actual-manifest',str(gold),'--expected-sha256','0'*64,'--root',str(root),
                  '--cache',str(root/'cache'),'--output',str(gold)]
            with patch.object(sys,'argv',argv),patch('scripts.evaluate_memory_taxonomy.TypeSafeHttpClient',side_effect=AssertionError('provider constructed')):
                with self.assertRaises(ValueError):main()
            self.assertEqual(gold.read_text(),'[]')

    def test_artifact_guards_protect_source_state_backup_receipts_and_directory_inputs(self):
        from second_brain_mcp.catalog_artifact_paths import validate_artifact_paths
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'wiki').mkdir();source=root/'wiki/source.md';source.write_text('body')
            alias=root/'diagnostic-link';alias.hardlink_to(source)
            for output in (source,root/'.second-brain-state/state.sqlite3',alias):
                with self.assertRaises(ValueError):validate_artifact_paths(root=root,outputs=[output])
            cache=root/'old-cache';cache.mkdir()
            with self.assertRaises(ValueError):validate_artifact_paths(inputs=[cache],directories=[cache/'new-cache'])
            backup=root/'backup';receipt=root/'backup.catalog-backup.json'
            with self.assertRaises(ValueError):validate_artifact_paths(outputs=[backup,receipt,receipt])

class CoverageGateTests(unittest.TestCase):
    def test_capture_runtime_refuses_historical_profile_without_explicit_coverage(self):
        from second_brain_mcp.capture_taxonomy import _validated
        from second_brain_mcp.memory_taxonomy import TAXONOMY_VERSION
        profile={'valid':True,'complete':True,'version':TAXONOMY_VERSION,'model':'jev-1.14.0',
                 'cases':61,'eligible':61,'incorrect_auto':0}
        class Store:
            def get_state(self,*args):return {'taxonomy':profile}
        self.assertTrue(_validated(Store(),'jev-1.14.0'))
        del profile['complete'];self.assertFalse(_validated(Store(),'jev-1.14.0'))

    def test_actual_reports_distinguish_tag_only_from_full_abstention(self):
        from test_catalog_actual_evaluation import ActualEvaluationTests
        fixture=ActualEvaluationTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        def tags_only(state,questions):
            yes={qid for qid,q in questions.items() if q['instructions'].get('tag')=='deployment'}
            return {**response(questions,yes),'model':fixture.client.model,'usage':{'input_tokens':1}}
        fixture.client.evaluate=tags_only
        report=fixture.run_eval()
        self.assertEqual((report['category_abstentions'],report['tag_only'],report['full_abstentions']),(1,1,0))

class OwnershipRestoreGuardTests(unittest.TestCase):
    def test_concurrent_page_change_after_undo_never_restores_ownership(self):
        from test_catalog_normalization import NormalizationTests
        from second_brain_mcp import catalog_normalization as module
        from second_brain_mcp.frontmatter import parse_frontmatter
        from second_brain_mcp.triage_store import TriageStore
        from unittest.mock import patch
        fixture=NormalizationTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        store=TriageStore(fixture.root)
        store.set_state('owned_metadata:wiki/page.md',{'categories_json':parse_frontmatter(fixture.before)['categories_json'],'unrelated':'keep'})
        plan=fixture.manifest();module.apply_wiki_normalization(fixture.root,plan)
        owned=store.get_state('owned_metadata:wiki/page.md',{})
        original=module.apply_operation
        def concurrent_edit(*args,**kwargs):
            result=original(*args,**kwargs)
            if kwargs['kind']=='undo':
                page=fixture.root/'wiki/page.md';page.write_bytes(page.read_bytes()+b'concurrent manual edit')
            return result
        with patch.object(module,'apply_operation',side_effect=concurrent_edit):
            with self.assertRaises(ValueError):module.undo_wiki_normalization(fixture.root,plan)
        self.assertEqual(store.get_state('owned_metadata:wiki/page.md',{}),owned)

class CombinedUndoPreflightTests(unittest.TestCase):
    def test_stale_wiki_prevents_capture_deletion_before_any_undo(self):
        from test_catalog_capture_normalization import CaptureNormalizationTests
        from second_brain_mcp.catalog_normalization import plan_wiki_normalization,seal
        from second_brain_mcp.catalog_capture_normalization import plan_capture_normalization
        from second_brain_mcp.catalog_cli import main
        from contextlib import redirect_stdout
        from io import StringIO
        import json,subprocess
        fixture=CaptureNormalizationTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        root=fixture.root;(root/'wiki').mkdir();page=root/'wiki/page.md'
        page.write_bytes(b'---\ntitle: Deployment\ntags_json: ["software-deployment"]\n---\nBody')
        for args in [('init','-q'),('config','user.name','Test'),('config','user.email','test@example.invalid'),('add','wiki'),('commit','-qm','seed')]:
            subprocess.run(['git',*args],cwd=root,check=True,capture_output=True)
        wiki=plan_wiki_normalization(root)
        plan=seal({'kind':'catalog-legacy-normalization','root':str(root),'version':wiki['version'],
                   'catalog_sha256':wiki['catalog_sha256'],'wiki':wiki,'captures':plan_capture_normalization(root)})
        path=root/'plan.json';path.write_text(json.dumps(plan))
        with redirect_stdout(StringIO()):main(['apply','--manifest',str(path),'--backup',str(root/'backup'),'--output',str(root/'receipts.json')])
        self.assertEqual(len(fixture.rows()),2);page.write_text('changed after apply')
        with self.assertRaises(ValueError):main(['undo','--manifest',str(path),'--output',str(root/'undo.json')])
        self.assertEqual(len(fixture.rows()),2);self.assertEqual(page.read_text(),'changed after apply')
