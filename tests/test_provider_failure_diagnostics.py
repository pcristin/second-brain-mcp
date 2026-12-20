"""Provider failure diagnostics retain reason codes, never upstream/private text."""
import json
import tempfile
import unittest
from pathlib import Path
from second_brain_mcp.jev_metrics import evaluate_provider
from second_brain_mcp.metrics import metrics_status
from second_brain_mcp.typesafe_client import TypeSafeError

class FailureDiagnosticsTests(unittest.TestCase):
    def record(self, detail):
        class Client:
            def evaluate(self, state, questions):
                raise TypeSafeError('invalid_response', detail=detail)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(TypeSafeError):
                evaluate_provider(root, Client(), {'private':'memory-secret'}, {}, 'jev-1.13.0')
            raw = (root/'.second-brain-cache/metrics.jsonl').read_text()
            return json.loads(raw), metrics_status(root)['jev'], raw

    def test_validation_failure_code_survives_into_operational_summary(self):
        record, summary, raw = self.record('probability_mass')
        self.assertEqual(record['validation_detail'], 'probability_mass')
        self.assertEqual(summary['by_validation_detail'], {'probability_mass':1})
        self.assertEqual(summary['by_provider_outcome'], {'provider_invalid_response':1})
        self.assertNotIn('memory-secret', raw)

    def test_arbitrary_error_details_are_never_recorded(self):
        for detail in ('upstream body with private-token', 'http_status_403 private-token', ''):
            with self.subTest(detail=detail):
                record, summary, raw = self.record(detail)
                self.assertEqual(record['validation_detail'], 'unknown')
                self.assertNotIn('private-token', raw)
                self.assertEqual(summary['by_validation_detail'], {'unknown':1})

    def test_allowlisted_transport_status_is_reduced_to_fixed_category(self):
        record, summary, _ = self.record('http_status_422')
        self.assertEqual(record['validation_detail'], 'http_status')
        self.assertEqual(summary['by_validation_detail'], {'http_status':1})
