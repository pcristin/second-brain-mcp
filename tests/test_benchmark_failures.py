"""Local child-process regressions. No peer installations or customer data."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from benchmarks.retrieval.client import Client, read_message
from benchmarks.retrieval.metrics import aggregate, score


DOC = "wiki/0000000000000001.md"
SHUTDOWN = """
import json
import resource
import sys
for line in sys.stdin:
    if json.loads(line)['op'] == 'close':
        print(json.dumps({"peak_kib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}),flush=True)
        break
    else:
        print(json.dumps({"failed":True}),flush=True)
"""


def worker(script):
    return subprocess.Popen([sys.executable, "-IS", "-c", script], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, bufsize=0)


class WorkerTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux") and Path("/proc/self/status").is_file(),
                         "requires Linux VmHWM")
    def test_parent_resident_pages_do_not_pollute_worker_high_water_mark(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Linux getrusage maxrss can retain the launcher's resident
            # size across exec. VmHWM measures the new address space.
            memory = bytearray(32 * 1024 * 1024)
            with Client("second", tmp, {DOC: b"Markdown"}) as client:
                client.process = worker("""
import json
with open('/proc/self/status') as status:
    kib = next(int(line.split()[1]) for line in status if line.startswith('VmHWM:'))
print(json.dumps({'own':kib}),flush=True)
""" + SHUTDOWN)
                observed = read_message(client.process, 5)["own"]
            self.assertEqual(len(memory), 32 * 1024 * 1024)
            self.assertGreaterEqual(client.peak_kib, observed)
            self.assertLess(client.peak_kib, observed + 4 * 1024)

    def test_dead_transport_stops_worker_but_explicit_query_failure_is_recoverable(self):
        with tempfile.TemporaryDirectory() as tmp:
            with Client("second", tmp, {DOC: b"Markdown"}) as client:
                client.process = worker("import sys;sys.stdin.readline()")
                self.assertEqual(client.search("first")[:2], ([], "failed"))
                self.assertIsNone(client.process)
                self.assertEqual(client.search("later")[:2], ([], "unavailable"))
            with Client("second", tmp, {DOC: b"Markdown"}) as client:
                client.process = worker(SHUTDOWN)
                self.assertEqual(client.search("first")[:2], ([], "failed"))
                self.assertEqual(client.search("later")[:2], ([], "failed"))
                self.assertIsNotNone(client.process)

    def test_skipped_requests_cannot_improve_latency_or_quality(self):
        case = {"id": "q-1", "topic":"topic", "category":"exact", "expected_paths":[DOC]}
        timeout = score(case, "second", 0, 10000.5, [], error="timeout")
        missed = [score(case, "second", i, 0.001, [], error="unavailable") for i in range(1, 5)]
        result = aggregate([timeout, *missed])
        self.assertEqual(result["p50_ms"], 10000.5)
        self.assertEqual(result["p95_ms"], 10000.5)
        self.assertEqual(result["attempts"], 1)
        self.assertEqual(result["observations"], 5)
        self.assertEqual(result["errors"], 5)
        self.assertEqual(result["coverage_at_5"], 0)
        self.assertIsNone(aggregate(missed)["p95_ms"])
