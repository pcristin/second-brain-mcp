"""The operational report reads a finite journal prefix across live appends."""
from pathlib import Path
import tempfile
import unittest

from second_brain_mcp.metrics import METRICS_LOG_REL, _snapshot_lines, metrics_status


class MetricsSnapshotTests(unittest.TestCase):
    def test_report_keeps_its_open_prefix_when_an_event_is_appended(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "metrics.jsonl"
            path.write_bytes(b'first\r\nsecond\n')
            with_prefix = _snapshot_lines(path)
            self.assertEqual(next(with_prefix), 'first\r\n')
            with path.open('ab') as handle:
                handle.write(b'third\n')
            self.assertEqual(list(with_prefix), ['second\n'])
            self.assertEqual(list(_snapshot_lines(path))[-1], 'third\n')

    def test_corrupt_row_between_events_and_last_row_without_newline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / METRICS_LOG_REL
            log.parent.mkdir()
            row = b'{"event":"tool_call","tool":"capture","ok":true}'
            log.write_bytes(row + b'\r\n\xff{\n' + row)
            self.assertEqual(metrics_status(root)['tool_calls']['ok'], 2)
