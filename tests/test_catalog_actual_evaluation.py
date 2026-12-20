"""Actual evidence stays isolated from immutable reviewed reference labels."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from test_controlled_taxonomy_evidence import response


class ActualEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name); (self.root/'wiki').mkdir(); (self.root/'raw/sources').mkdir(parents=True)
        self.raw = b'---\ntags_json: ["finance"]\n---\nSoftware deployment.\n' + b'x'*5000
        (self.root/'raw/sources/evidence.md').write_bytes(self.raw)
        page = b'---\ncategories_json: ["finance"]\n---\nLEAKED GOLD ANSWER'
        (self.root/'wiki/page.md').write_bytes(page)
        self.case = {'id': 1, 'title': 'Software deployment', 'path': 'wiki/page.md',
                     'source_ref': 'raw/sources/evidence.md', 'source_sha256': hashlib.sha256(page).hexdigest(),
                     'categories': ['technology','work'], 'tags': ['software-deployment']}
        self.manifest = self.root/'frozen.json'; self.manifest.write_text(json.dumps([self.case]))
        self.digest = hashlib.sha256(self.manifest.read_bytes()).hexdigest()
        self.calls = []
        outer = self
        class Client:
            model = 'jev-1.14.0'
            def evaluate(self, state, questions):
                outer.calls.append(state)
                yes = {'category_technology'} | {k for k,q in questions.items() if q['instructions'].get('tag') == 'deployment'}
                return {**response(questions,yes), 'model': self.model, 'usage': {'input_tokens': 10}}
        self.client = Client()

    def run_eval(self, **kwargs):
        from second_brain_mcp.catalog_actual_evaluation import evaluate_manifest
        return evaluate_manifest(self.root,self.manifest,self.digest,self.client,self.root/'cache',**kwargs)

    def test_source_ref_full_coverage_without_gold_leakage_and_reference_metrics(self):
        report = self.run_eval()
        self.assertEqual(len(self.calls),2)
        self.assertNotIn('LEAKED',str(self.calls)); self.assertNotIn('tags_json',str(self.calls))
        self.assertTrue(report['complete']); self.assertEqual(report['category_precision'],1)
        self.assertEqual(report['category_recall'],.5); self.assertEqual(report['exact_categories'],0)
        self.assertEqual(report['tag_candidate_coverage'],1)
        self.assertFalse(report['valid']); self.assertEqual(self.digest,hashlib.sha256(self.manifest.read_bytes()).hexdigest())
        self.calls.clear(); self.run_eval(); self.assertEqual(self.calls,[])

    def test_changed_reference_or_any_source_fails_before_calls(self):
        from second_brain_mcp.catalog_actual_evaluation import evaluate_manifest
        with self.assertRaises(ValueError): evaluate_manifest(self.root,self.manifest,'0'*64,self.client,self.root/'cache')
        (self.root/'wiki/page.md').write_text('changed')
        with self.assertRaises(ValueError): self.run_eval()
        self.assertEqual(self.calls,[])

    def test_provider_failure_never_accepts_partial_passage_labels(self):
        original = self.client.evaluate
        def evaluate(state,questions):
            if self.calls: raise ValueError('provider text must not appear in report')
            return original(state,questions)
        self.client.evaluate = evaluate
        report = self.run_eval()
        self.assertFalse(report['complete']); self.assertEqual(report['abstentions'],1)
        self.assertEqual(report['rows'][0]['categories'],[])
        self.assertEqual(report['errors'],1); self.assertNotIn('provider text',str(report))

    def test_cache_is_source_and_request_bound(self):
        self.run_eval(); self.calls.clear()
        self.case['title']='Changed heading'; self.manifest.write_text(json.dumps([self.case]))
        self.digest=hashlib.sha256(self.manifest.read_bytes()).hexdigest()
        self.run_eval(); self.assertEqual(len(self.calls),2)

    def test_explicit_operator_cache_import_requires_matching_full_identity(self):
        from second_brain_mcp.catalog_actual_evaluation import encoded,sha
        report=self.run_eval(); row=report['rows'][0]
        snapshot=json.loads(next((self.root/'cache').glob('snapshot-*.json')).read_bytes())[0]
        old={k:v for k,v in snapshot.items() if k!='title_sha256'}
        source=self.root/'cache'/sha(json.dumps(snapshot,sort_keys=True).encode())
        legacy=self.root/'legacy'/sha(json.dumps(old,sort_keys=True).encode());legacy.mkdir(parents=True)
        for i in range(2):(legacy/f'{i}.json').write_bytes((source/f'{i}.json').read_bytes())
        (legacy/'result.json').write_bytes(encoded({**old,'coverage':{'complete':True}}))
        import shutil
        shutil.rmtree(self.root/'cache');self.calls.clear()
        imported=self.run_eval(operator_cache=self.root/'legacy')
        self.assertEqual(self.calls,[]);self.assertTrue(imported['complete'])

    def test_numeric_redaction_precedes_questions_requests_and_cache(self):
        self.case['id']=41; self.manifest.write_text(json.dumps([self.case]));self.digest=hashlib.sha256(self.manifest.read_bytes()).hexdigest()
        evidence=self.root/'raw/sources/evidence.md';evidence.write_bytes(self.raw+b' lock combination 123456')
        self.run_eval(redact_ids=(41,))
        self.assertNotIn('123456',str(self.calls))
        self.assertIn('lock combination redacted',str(self.calls))
