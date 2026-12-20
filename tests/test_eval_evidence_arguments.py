import json
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from test_claim_attributes import case
from test_evidence_arguments import arguments as body
from test_source_relationships import raw


class ArgumentRunnerTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec('scripts.eval_evidence_arguments'),'bounded runner missing')
        from scripts import eval_evidence_arguments
        self.e=eval_evidence_arguments

    def test_freeze_is_bound_to_all_evidence_and_implementation(self):
        m=self.e.freeze({'cases':[case()]})
        self.assertEqual(len(m['requests']),4)
        changed=case();changed['documents'][1]['text']+=' More evidence.'
        self.assertNotEqual(m['fingerprint'],self.e.freeze({'cases':[changed]})['fingerprint'])
        with tempfile.TemporaryDirectory() as d:
            m['implementation_hashes']={}
            with self.assertRaisesRegex(ValueError,'manifest_or_implementation_changed'):
                self.e.run(m,Path(d),lambda r:None)

    def test_replay_is_read_only_and_keeps_missing_request_visible(self):
        m=self.e.freeze({'cases':[case()]})
        with tempfile.TemporaryDirectory() as d:
            ledger=Path(d)
            result=self.e.run(m,ledger,lambda r:self.fail('network'),allow_new=False)
            self.assertEqual(len(result['rows']),4)
            self.assertTrue(all(r['failure']=='not_attempted' for r in result['rows']))
            self.assertEqual(list(ledger.iterdir()),[])

    def test_receipts_reused_without_retry_or_overwriting_prior_failure(self):
        with tempfile.TemporaryDirectory() as d:
            ledger=Path(d)
            m=self.e.freeze({'cases':[case()]},ledger=ledger)
            def attempt(req):return {'result':raw(body())} if req['arm']=='arguments_quotes' else {'failure':'http_429'}
            first=self.e.run(m,ledger,attempt)
            self.assertEqual(first['rows'][0]['failure'],'http_429')
            self.assertEqual(first['rows'][1]['failure'],'not_attempted')
            before={p.name:p.read_bytes() for p in ledger.glob('*.json')}
            replay=self.e.run(m,ledger,lambda r:self.fail('retry'),allow_new=False)
            self.assertEqual(replay['rows'],first['rows'])
            self.assertEqual(before,{p.name:p.read_bytes() for p in ledger.glob('*.json')})

    def test_existing_unknown_reservations_block_calls_and_default_is_not_raised(self):
        with tempfile.TemporaryDirectory() as d:
            ledger=Path(d)
            m=self.e.freeze({'cases':[case()]},ledger=ledger)
            (ledger/'old.json').write_text(json.dumps({'reservation_usd':20,'failure':'unknown'}))
            result=self.e.run(m,ledger,lambda r:self.fail('over budget'))
            self.assertTrue(all(r['failure']=='not_attempted' for r in result['rows']))
            for kwargs in [{'budget':25},{'budget':36,'budget_ceiling':36},
                           {'budget':25,'budget_ceiling':float('nan')}]:
                with self.assertRaises(ValueError):self.e.run(m,ledger,lambda r:None,**kwargs)

    def test_complete_candidate_retains_full_matrix_and_unchanged_receipt_on_replay(self):
        with tempfile.TemporaryDirectory() as d:
            ledger=Path(d)
            m=self.e.freeze({'cases':[case()]},arms=['arguments_quotes'],ledger=ledger)
            first=self.e.run(m,ledger,lambda r:{'result':raw(body())},
                             budget=35,budget_ceiling=35)
            self.assertEqual(first['rows'][0]['assessment']['judgment'],'supported')
            replay=self.e.run(m,ledger,lambda r:self.fail('network'),allow_new=False)
            self.assertEqual(first['rows'],replay['rows'])
            self.assertFalse(replay['production_eligible'])

    def test_live_manifest_cannot_substitute_ledger_or_omit_binding(self):
        with tempfile.TemporaryDirectory() as d:
            ledger=Path(d)/'original'
            m=self.e.freeze({'cases':[case()]},ledger=ledger)
            for manifest,target in [(m,Path(d)/'other'),(self.e.freeze({'cases':[case()]}),ledger)]:
                with self.assertRaises(ValueError):
                    self.e.run(manifest,target,lambda r:self.fail('network'))
            self.assertEqual(list(Path(d).iterdir()),[])

    def test_wrong_receipt_identity_rejected(self):
        m=self.e.freeze({'cases':[case()]},arms=['arguments_quotes'])
        with tempfile.TemporaryDirectory() as d:
            ledger=Path(d)
            (ledger/(m['requests'][0]['id']+'.json')).write_text(json.dumps({'request_sha256':'wrong'}))
            with self.assertRaises(ValueError):
                self.e.run(m,ledger,lambda r:self.fail('network'),allow_new=False)


if __name__=='__main__':unittest.main()
