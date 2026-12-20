"""Retired model-draft experiment cannot invoke providers or approve releases."""
from contextlib import redirect_stdout
import io
import json
import unittest
from unittest.mock import patch
from scripts import eval_capture_review


class RetiredCaptureEvaluationTests(unittest.TestCase):
    def test_retired_entrypoint_fails_closed_without_network_or_environment_loading(self):
        output=io.StringIO()
        with patch('socket.socket.connect',side_effect=AssertionError('network forbidden')), redirect_stdout(output):
            code=eval_capture_review.main()
        self.assertEqual(code,2)
        notice=json.loads(output.getvalue())
        self.assertEqual(notice['status'],'retired')
        self.assertFalse(notice['release_gate_passed'])
        self.assertIn('eval_capture.py',notice['replacement'])
