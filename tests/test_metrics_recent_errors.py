"""Operational failures survive successful monitoring without leaking payloads."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from second_brain_mcp.metrics import METRICS_LOG_REL, metrics_status
from second_brain_mcp.vault_health_adapter import _recent_operational_errors


class RecentErrorsTests(unittest.TestCase):
    def read(self, records, **kwargs):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / METRICS_LOG_REL
            path.parent.mkdir()
            path.write_text('\n'.join(json.dumps(record) for record in records))
            return metrics_status(root, **kwargs)

    def test_successful_polling_does_not_evict_failure_or_correlation(self):
        now = datetime.now(timezone.utc).isoformat()
        failure = dict(ts=now, event='tool_call', tool='read_page', ok=False,
                       request_id='req-1', tool_call_id='call-1',
                       error_code='invalid_request', error_type='ValueError',
                       failure_stage='argument_validation', error='private payload',
                       query='private query', client='private client', ip='192.0.2.1',
                       path='/private/file', arguments={'secret': 'private value'})
        success = dict(ts=now, event='http_request', status=200, method='GET')
        status = self.read([failure] + [success] * 30, recent_limit=2)
        self.assertEqual(len(status['recent_events']), 2)
        errors = status['recent_errors']
        self.assertEqual(len(errors), 1)
        for key in ('request_id', 'tool_call_id', 'error_code', 'error_type', 'failure_stage'):
            self.assertEqual(errors[0][key], failure[key])
        for key in ('error', 'query', 'client', 'ip', 'path', 'arguments'):
            self.assertNotIn(key, errors[0])
        self.assertEqual(_recent_operational_errors(status), errors)

    def test_only_last_twenty_failures_with_valid_past_day_timestamps(self):
        now = datetime.now(timezone.utc)
        records = [dict(ts=(now - timedelta(minutes=30-i)).isoformat(),
                        event='http_request', status='503', request_id=str(i))
                   for i in range(25)]
        for timestamp in ((now - timedelta(days=2)).isoformat(),
                          (now + timedelta(hours=1)).isoformat(), 'malformed',
                          now.replace(tzinfo=None).isoformat(), None, 123):
            records.append(dict(ts=timestamp, event='tool_call', ok=False))
        records.extend([[], None, 'not a record'])
        status = self.read(records)
        self.assertEqual([r['request_id'] for r in status['recent_errors']],
                         [str(i) for i in range(5, 25)])

    def test_empty_dedicated_window_does_not_fall_back_to_stale_events(self):
        metrics = {'recent_errors': [], 'recent_events': [dict(event='tool_call', ok=False)]}
        self.assertEqual(_recent_operational_errors(metrics), [])

    def test_semantic_abstention_is_not_operational_failure(self):
        now = datetime.now(timezone.utc).isoformat()
        records = [dict(ts=now, event='jev_judgment', status='unchecked'),
                   dict(ts=now, event='tool_call', ok=True, status='partial')]
        self.assertEqual(self.read(records)['recent_errors'], [])


if __name__ == '__main__':
    unittest.main()
