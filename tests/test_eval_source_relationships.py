import json
from importlib.util import find_spec
from pathlib import Path
import tempfile
import unittest

from test_source_relationships import case,raw


def attempt(req):
    rows=[{'id':i,'relationship':'irrelevant','explanation':'Unrelated.','quotes':[]}
          for i in req['targets']]
    return {'result':raw({'considered_source_ids':[d['id'] for d in req['case']['documents']],
                         'relationships':rows}), 'failure':'','elapsed_seconds':.01}


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec('scripts.eval_source_relationships'),
                             'whole-inventory relationship runner is missing')
        from scripts import eval_source_relationships
        self.e=eval_source_relationships

    def test_batches_partition_every_source_without_filtering_context(self):
        manifest=self.e.freeze({'cases':[case()]},arms=['baseline'],batch_size=1)
        self.assertEqual([r['targets'] for r in manifest['requests']],[['a'],['b']])
        self.assertTrue(all(len(r['case']['documents'])==2 for r in manifest['requests']))
        changed=json.loads(json.dumps(manifest));changed['requests'].pop()
        from second_brain_mcp.assertion_verification import digest
        changed['fingerprint']=digest({k:v for k,v in changed.items() if k!='fingerprint'})
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):self.e.run(changed,Path(directory),attempt)

    def test_empty_inventory_cannot_be_vacuously_complete(self):
        c=case();c['documents']=[]
        with self.assertRaises(ValueError):self.e.freeze({'cases':[c]})

    def test_replay_is_identical_and_never_calls_network(self):
        manifest=self.e.freeze({'cases':[case()]},arms=['baseline'],batch_size=1)
        with tempfile.TemporaryDirectory() as directory:
            ledger=Path(directory)
            result=self.e.run(manifest,ledger,attempt)
            before={p.name:p.read_bytes() for p in ledger.glob('*.json')}
            def forbidden(req):raise AssertionError('unexpected provider call')
            replay=self.e.run(manifest,ledger,forbidden,allow_new=False)
            self.assertEqual(result['rows'],replay['rows'])
            self.assertEqual(before,{p.name:p.read_bytes() for p in ledger.glob('*.json')})
            self.assertTrue(result['cases'][0]['complete'])
            self.assertEqual(result['cases'][0]['judgment'],'insufficient')

    def test_failed_batch_never_produces_complete_claim(self):
        manifest=self.e.freeze({'cases':[case()]},arms=['baseline'],batch_size=1)
        def fail_second(req):
            return attempt(req) if req['targets']==['a'] else {'failure':'transport_error','result':None}
        with tempfile.TemporaryDirectory() as directory:
            result=self.e.run(manifest,Path(directory),fail_second)
            self.assertFalse(result['cases'][0]['complete'])
            self.assertIsNone(result['cases'][0]['judgment'])
            self.assertEqual(result['cases'][0]['missing_source_ids'],['b'])

    def test_preflight_rejection_consumes_no_attempt(self):
        manifest=self.e.freeze({'cases':[case()]},arms=['baseline'])
        def blocked(req):raise ValueError('privacy_changed')
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):self.e.run(manifest,Path(directory),attempt,preflight=blocked)
            self.assertEqual(list(Path(directory).glob('*.json')),[])

    def test_parallel_reservations_enforce_budget_and_do_not_retry(self):
        from second_brain_mcp.reasoning_eval_transport import reserve
        manifest=self.e.freeze({'cases':[case()]},arms=['baseline'],batch_size=1)
        budget=reserve(manifest['requests'][0]['payload'])+.000001
        def unknown(req):return {'failure':'transport_error','result':None}
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                self.e.run(manifest,Path(directory),unknown,budget=budget,workers=2)
            self.assertEqual(len(list(Path(directory).glob('*.json'))),1)
            with self.assertRaises(ValueError):
                self.e.run(manifest,Path(directory),attempt,budget=budget,workers=2)
            self.assertEqual(len(list(Path(directory).glob('*.json'))),1)

    def test_missing_replay_receipt_cannot_start_an_attempt(self):
        manifest=self.e.freeze({'cases':[case()]},arms=['baseline'])
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                self.e.run(manifest,Path(directory),attempt,allow_new=False)
            self.assertFalse(list(Path(directory).glob('*.json')))

    def test_cli_budget_cannot_raise_experiment_ceiling(self):
        manifest=self.e.freeze({'cases':[case()]},arms=['baseline'])
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                self.e.run(manifest,Path(directory),attempt,budget=20.01)
            self.assertFalse(list(Path(directory).glob('*.json')))

    def test_explicit_ceiling_increase_is_bounded_and_does_not_change_default(self):
        manifest=self.e.freeze({'cases':[case()]},arms=['baseline'])
        with tempfile.TemporaryDirectory() as directory:
            ledger=Path(directory)
            with self.assertRaises(ValueError):
                self.e.run(manifest,ledger,attempt,budget=25)
            for budget,ceiling in [(25.01,25),(25,25.01),(25,float('nan'))]:
                with self.assertRaises(ValueError):
                    self.e.run(manifest,ledger,attempt,budget=budget,budget_ceiling=ceiling)
            self.assertFalse(list(ledger.glob('*.json')))
            result=self.e.run(manifest,ledger,attempt,budget=25,budget_ceiling=25)
            self.assertTrue(result['cases'][0]['complete'])


if __name__=='__main__':unittest.main()
