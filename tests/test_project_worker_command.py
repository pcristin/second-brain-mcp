"""Manually advancing a briefing uses only explicitly supplied settings."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


COMMAND = Path(__file__).resolve().parents[1] / 'scripts' / 'verify_project_state.py'


class ProjectWorkerCommandTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        (self.root / 'wiki').mkdir()
        self.settings = self.root / 'worker settings'
        self.settings.write_text('SECOND_BRAIN_TRIAGE_ENABLED=1\n'
                                 'SECOND_BRAIN_JEV_READ_VERIFICATION=1\n', encoding='utf-8')

    def run_worker(self, *args, **env):
        return subprocess.run(
            [sys.executable, '-I', '-B', COMMAND, '--root', self.root, '--max-batches', '1', *args],
            cwd=self.root, env={'HOME': str(self.root), **env},
            capture_output=True, text=True, timeout=30)

    def test_file_is_explicit_and_exported_values_win(self):
        env = {'SECOND_BRAIN_ENV_FILE': str(self.settings)}
        disabled = {'processed': 0, 'reason': 'verification_disabled'}
        unchanged = self.run_worker(**env)
        self.assertEqual(unchanged.returncode, 0, unchanged.stderr)
        self.assertEqual(json.loads(unchanged.stdout), disabled)
        enabled = self.run_worker('--env-file', self.settings, **env)
        self.assertEqual(enabled.returncode, 0, enabled.stderr)
        self.assertEqual(json.loads(enabled.stdout), {'processed': 0})
        overridden = self.run_worker('--env-file', self.settings, SECOND_BRAIN_TRIAGE_ENABLED='0')
        self.assertEqual(json.loads(overridden.stdout), disabled)

    def test_unreadable_settings_stop_before_opening_a_vault(self):
        self.settings.write_bytes(b'invalid-settings-\xff')
        for path in (self.settings, self.root / 'missing'):
            result = self.run_worker('--env-file', path)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn(str(path), result.stderr)
            self.assertNotIn('invalid-settings', result.stderr)
            self.assertFalse((self.root / '.second-brain-state').exists())
