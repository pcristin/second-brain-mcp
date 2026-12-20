import importlib.util
import json
import tempfile
from pathlib import Path
import unittest
from second_brain_mcp import assertion_verification as c
import test_assertion_verification as fixtures


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        fixture=fixtures.AssertionVerificationTests();fixture.setUp()
        self.plan=fixture.plan()
        self.origin={'cases':[{'id':'case','expected':True,'plan':self.plan}]}
        self.origin['fingerprint']=c.digest(self.origin)

    def module(self):
        self.assertIsNotNone(importlib.util.find_spec('scripts.eval_verification_focus'), 'paired evaluation missing')
        from scripts import eval_verification_focus
        return eval_verification_focus

    def test_freeze_keeps_support_and_corpus_and_rejects_changed_origin(self):
        m=self.module();f=m.freeze(self.origin)
        self.assertEqual(set(f['cases'][0]['plans']),{'exact_repeat','bound'})
        for p in f['cases'][0]['plans'].values():
            self.assertEqual(p['hashes'],self.plan['hashes'])
            self.assertEqual(p['tasks'][0],self.plan['tasks'][0])
        self.origin['cases'][0]['plan']['tasks'].pop()
        with self.assertRaises(ValueError):m.freeze(self.origin)

    def test_read_only_replay_of_missing_receipts_creates_nothing(self):
        m=self.module();f=m.freeze(self.origin)
        with tempfile.TemporaryDirectory() as directory:
            out=Path(directory)/'absent'
            r=m.evaluate(f,out,lambda *args:self.fail('provider called'),replay=True)
            self.assertFalse(out.exists())
            self.assertTrue(all(not row['result']['coverage']['complete'] for row in r['rows']))

    def test_malformed_results_never_pass_and_resume_does_not_retry(self):
        m=self.module();f=m.freeze(self.origin);calls=[]
        def attempt(plan,t):
            calls.append(t['id']);r=fixtures.response(t,plan['model'])
            del r['result']['answers'][next(iter(t['questions']))]
            return r
        with tempfile.TemporaryDirectory() as directory:
            out=Path(directory);r=m.evaluate(f,out,attempt)
            self.assertEqual(r['totals']['valid_responses'],0)
            self.assertEqual(r['totals']['missing_or_invalid'],5)
            self.assertEqual(len(calls),5)  # identical support shared
            again=m.evaluate(f,out,lambda *args:self.fail('retried'))
            replay=m.evaluate(f,out,lambda *args:self.fail('replay call'),replay=True)
            self.assertEqual(r['rows'],again['rows']);self.assertEqual(r['rows'],replay['rows'])

    def test_reused_receipt_hash_is_bound_before_any_result_can_be_used(self):
        m=self.module();t=self.plan['tasks'][0]
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/'support.json';p.write_text(json.dumps(fixtures.response(t,self.plan['model'])))
            refs={t['id']:{'path':str(p),'sha256':c.sha256(p.read_bytes())}}
            f=m.freeze(self.origin,refs);p.write_text('{}')
            out=Path(directory)/'output';out.mkdir()
            with self.assertRaises(ValueError):m.evaluate(f,out,lambda *args:self.fail('provider called'))
