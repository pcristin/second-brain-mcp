import json
from importlib.util import find_spec
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_eval_source_relationships import attempt
from test_source_relationships import case
from scripts import eval_source_relationships as runner


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec('scripts.audit_source_relationships'))
        from scripts.audit_source_relationships import audit
        self.audit=audit
        self.manifest=runner.freeze({'cases':[case()]},arms=['baseline'],batch_size=1)

    def test_completed_run_replays_identically_without_network_or_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger=Path(directory);original=runner.run(self.manifest,ledger,attempt)
            before={p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in ledger.iterdir()}
            with patch.object(runner.transport,'send',side_effect=AssertionError('network')) as send:
                replay=self.audit(self.manifest,ledger)
            send.assert_not_called()
            self.assertEqual(replay['rows'],original['rows'])
            self.assertEqual(replay['cases'],original['cases'])
            self.assertEqual(replay['unattempted_request_ids'],[])
            self.assertEqual(before,{p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in ledger.iterdir()})

    def test_missing_receipt_remains_in_denominator_and_blocks_claim(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger=Path(directory);req=self.manifest['requests'][0]
            receipt=attempt(req)|{'request_sha256':req['id'],'reservation_usd':0.5}
            (ledger/(req['id']+'.json')).write_text(json.dumps(receipt))
            result=self.audit(self.manifest,ledger)
            self.assertEqual(len(result['rows']),2)
            self.assertEqual(result['rows'][1]['failure'],'not_attempted')
            self.assertEqual(result['unattempted_request_ids'],[self.manifest['requests'][1]['id']])
            self.assertFalse(result['cases'][0]['complete'])
            self.assertIsNone(result['cases'][0]['judgment'])
            self.assertEqual(result['cases'][0]['missing_source_ids'],['b'])
            self.assertEqual(len(list(ledger.iterdir())),1)

    def test_interrupted_attempt_stays_distinct_from_unattempted_and_reserved(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger=Path(directory);req=self.manifest['requests'][0]
            (ledger/(req['id']+'.json')).write_text(json.dumps({
                'request_sha256':req['id'],'reservation_usd':0.5,'failure':'attempt_interrupted'}))
            result=self.audit(self.manifest,ledger)
            self.assertEqual(result['attempted_request_ids'],[req['id']])
            self.assertEqual(result['rows'][0]['failure'],'attempt_interrupted')
            self.assertEqual(result['accounting']['reserved_unknown_usd'],0.5)
            self.assertEqual(len(result['unattempted_request_ids']),1)

    def test_changed_manifest_or_receipt_identity_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger=Path(directory)
            changed=json.loads(json.dumps(self.manifest));changed['requests'].pop()
            with self.assertRaises(ValueError):self.audit(changed,ledger)
            req=self.manifest['requests'][0]
            (ledger/(req['id']+'.json')).write_text(json.dumps(
                attempt(req)|{'request_sha256':'wrong','reservation_usd':0.5}))
            with self.assertRaises(ValueError):self.audit(self.manifest,ledger)


if __name__=='__main__':unittest.main()
