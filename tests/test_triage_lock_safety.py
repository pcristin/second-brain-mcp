"""Cross-process regressions for the POSIX close() database-lock hazard."""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from second_brain_mcp.triage_store import TriageStore


@unittest.skipUnless(sys.platform.startswith('linux'), 'POSIX SQLite lock regression')
class TriageLockSafetyTests(unittest.TestCase):
    def test_constructor_preserves_database_lock_and_live_wal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = TriageStore(root)
            with store.transaction() as db:
                db.execute("INSERT INTO state VALUES('inflight', 'true')")
                TriageStore(root)
                probe = '''import fcntl, sys
with open(sys.argv[1], 'r+b') as f:
    try:
        fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB, 510, 0x40000002)
    except BlockingIOError:
        print('held')
    else:
        print('lost')
'''
                result = subprocess.check_output([sys.executable, '-c', probe, str(store.path)], text=True)
                self.assertEqual(result.strip(), 'held')
                subprocess.run([sys.executable, '-c',
                    'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute("SELECT * FROM state").fetchall(); c.close()',
                    str(store.path)], check=True)
                self.assertTrue(Path(str(store.path) + '-wal').exists())
            self.assertTrue(TriageStore(root).get_state('inflight'))
            self.assertEqual(store.path.stat().st_mode & 0o777, 0o600)

    def test_writer_waits_for_canonical_commit_longer_than_five_seconds(self):
        import threading
        import time
        with tempfile.TemporaryDirectory() as tmp:
            store = TriageStore(Path(tmp))
            locked = threading.Event()
            def canonical_commit():
                with store.transaction():
                    locked.set()
                    time.sleep(5.5)
            thread = threading.Thread(target=canonical_commit)
            thread.start()
            self.assertTrue(locked.wait(2))
            try:
                store.set_state('after_commit', True)
            finally:
                thread.join(10)
            self.assertTrue(store.get_state('after_commit'))

    def test_worker_stops_restart_loop_on_corrupt_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.second-brain-state').mkdir()
            (root / '.second-brain-state/triage.sqlite3').write_bytes(b'broken')
            result = subprocess.run([sys.executable, 'scripts/run_triage_worker.py',
                '--root', str(root), '--env-file', str(root / 'absent'), '--once'],
                text=True, capture_output=True)
            self.assertEqual(result.returncode, 78, result.stderr)
            self.assertIn('triage_database_corrupt', result.stderr)
            self.assertNotIn('Traceback', result.stderr)
