import json
from pathlib import Path
import tempfile
import unittest
from scripts import eval_reasoning_verifier as e
from test_reasoning_verifier import answer,case,response


class EvaluationTests(unittest.TestCase):
    def test_local_preflight_rejection_does_not_consume_provider_attempt(self):
        manifest=e.freeze({'cases':[case()]})
        def reject(_):raise ValueError('privacy_blocked')
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            with self.assertRaises(ValueError):e.run(manifest,folder,
                lambda _:self.fail('provider called despite preflight'),preflight=reject)
            self.assertEqual(list(folder.glob('*.json')),[])
            result=e.run(manifest,folder,lambda _:{'result':response(answer(),model=e.v.MODEL)})
            self.assertTrue(result['rows'][0]['assessment']['contract_valid'])

    def test_missing_replay_receipt_does_not_mutate_ledger(self):
        manifest=e.freeze({'cases':[case()]})
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            with self.assertRaises(ValueError):e.run(manifest,folder,
                lambda _:self.fail('network from replay'),allow_new=False)
            self.assertEqual(list(folder.glob('*.json')),[])

    def test_resume_reuses_success_and_failure_without_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);manifest=e.freeze({'cases':[case()]})
            calls=[]
            def attempt(request):
                calls.append(request['id'])
                return {'result':response(answer(),model=e.v.MODEL),'failure':'','elapsed_seconds':1}
            first=e.run(manifest,folder,attempt,budget=15)
            second=e.run(manifest,folder,lambda _:self.fail('repeat provider call'),budget=15)
            self.assertEqual(len(calls),1);self.assertEqual(first,second)
            self.assertTrue(first['rows'][0]['assessment']['contract_valid'])
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            first=e.run(manifest,folder,lambda _:{'failure':'http_503','result':None},budget=15)
            second=e.run(manifest,folder,lambda _:self.fail('retry failure'),budget=15)
            self.assertEqual(first,second);self.assertGreater(first['accounting']['reserved_unknown_usd'],0)

    def test_budget_blocks_before_disclosure_and_does_not_consume_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp);manifest=e.freeze({'cases':[case()]})
            with self.assertRaises(ValueError):e.run(manifest,folder,lambda _:self.fail('over budget'),budget=.001)
            self.assertEqual(list(folder.glob('*.json')),[])

    def test_changed_manifest_and_duplicate_cases_are_rejected(self):
        with self.assertRaises(ValueError):e.freeze({'cases':[case(),case()]})
        manifest=e.freeze({'cases':[case()]});manifest['requests'][0]['case']['claim']='Changed'
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):e.run(manifest,Path(tmp),lambda _:self.fail('changed'),budget=15)

    def test_interruption_marker_is_a_consumed_unresolved_attempt(self):
        manifest=e.freeze({'cases':[case()]});req=manifest['requests'][0]
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            (folder/(req['id']+'.json')).write_text(json.dumps({
                'request_sha256':req['id'],'failure':'attempt_interrupted','reservation_usd':1.0}))
            result=e.run(manifest,folder,lambda _:self.fail('retry interrupted'),budget=15)
            self.assertFalse(result['rows'][0]['assessment']['contract_valid'])
            self.assertEqual(result['accounting']['reserved_unknown_usd'],1)

if __name__=='__main__':unittest.main()
