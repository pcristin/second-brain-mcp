"""A reused journal prefix must be indistinguishable from a full replay."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from second_brain_mcp import metrics, metrics_report
from second_brain_mcp.metrics_history import HistoryCheckpoint


class MetricsHistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / metrics.METRICS_LOG_REL
        self.path.parent.mkdir()
        self.now = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
        self.old = self.now - timedelta(days=2)
        self.checkpoint = HistoryCheckpoint()

    def row(self, when, **fields):
        data = dict(ts=when.isoformat(), release_id="active", event="tool_call",
                    tool="recall_context", ok=True, mode="fast", duration_ms=24)
        return json.dumps({**data, **fields}).encode() + b"\n"

    def compare(self, now=None):
        with patch.object(metrics, "datetime", wraps=datetime) as clock:
            clock.now.return_value = now or self.now
            expected = metrics.metrics_status(self.root, release_id="active")
            result = metrics.metrics_status(self.root, release_id="active", checkpoint=self.checkpoint)
        self.assertEqual(result, expected)
        return result

    def test_reuses_aggregate_and_rolling_buffers_across_appends(self):
        self.path.write_bytes(
            b"".join(self.row(self.old, duration_ms=i, stage_local_ms=i, query="private") for i in range(1007))
            + self.row(self.old, event="jev_provider", input_tokens=57)
            + self.row(self.old, tool="capture_memory", outcome="recorded_unverified")
            + self.row(self.now, ok=False)
        )
        self.compare()
        self.assertNotIn(b"private", self.checkpoint.payload)
        with self.path.open("ab") as output:
            output.write(self.row(self.now, event="http_request", status=503))
            output.write(self.row(self.now, release_id="other"))
        with patch.object(metrics, "_accumulate_tool", wraps=metrics._accumulate_tool) as count:
            result = self.compare()
        # 1,010 tools in the reference scan plus two in the live suffix.
        self.assertEqual(count.call_count, 1012)
        self.assertEqual(result["current_release"]["sample_count"], 1)
        self.assertEqual(len(result["recent_errors"]), 2)

    def test_rolling_windows_cross_releases_but_never_make_current_slo_pass(self):
        from second_brain_mcp.ops_status import p0_reliability_status
        self.path.write_bytes(
            self.row(self.now - timedelta(days=31))
            + self.row(self.now - timedelta(days=30), tool="capture_memory", outcome="created")
            + self.row(self.now - timedelta(days=7), tool="save_memory")
            + self.row(self.old, release_id="older", mode="balanced", degraded=True,
                       degraded_reasons="rerank_timeout|arbitrary-private", stage_rerank_ms=3111)
            + self.row(self.now, release_id="older", duration_ms=500)
            + self.row(self.now, duration_ms=250)
            + self.row(self.now + timedelta(hours=1), duration_ms=4000)
        )
        result=self.compare()
        views=p0_reliability_status(result)["traffic_windows"]
        self.assertEqual("insufficient_data",result["slo"]["status"])
        self.assertEqual(1,views["release_24h"]["fast"]["count"])
        self.assertEqual(2,views["all_7d"]["fast"]["count"])
        self.assertEqual(500,views["all_7d"]["fast"]["p95_ms"])
        self.assertEqual(1,views["all_7d"]["save_memory"]["count"])
        self.assertEqual(0,views["all_7d"]["capture_memory"]["count"])
        self.assertEqual(1,views["all_30d"]["capture_memory"]["count"])
        self.assertEqual(2,views["all_30d"]["release_count"])
        self.assertEqual(3111,views["all_7d"]["balanced"]["rerank_p95_ms"])
        self.assertEqual(1,views["all_7d"]["balanced"]["rerank_timeout"])
        self.assertNotIn("arbitrary-private",json.dumps(views))
        later=self.compare(self.now+timedelta(minutes=1))["traffic_windows"]
        self.assertEqual(0,later["all_7d"]["save_memory"]["count"])
        self.assertEqual(0,later["all_30d"]["capture_memory"]["count"])

    def test_shadow_fallback_and_usage_are_private_and_separate_from_mcp_calls(self):
        self.path.write_bytes(
            self.row(self.old,event="answer_provider",route="shadow",luna_status="answered",
                     jev_status="missing_context",reason="accepted",input_tokens=23,answer="do-not-expose")
            + self.row(self.now,event="answer_provider",route="luna",luna_status="verification_unavailable",
                       jev_status="answered",fallback=True,reason="custom-secret",input_tokens=2)
            + self.row(self.now,tool="answer_context",duration_ms=3300)
        )
        result=self.compare()
        self.assertEqual(1,result["tool_calls"]["total"])
        view=result["traffic_windows"]["all_30d"]
        self.assertEqual(1,view["answer_context"]["count"])
        self.assertEqual(1,view["provider"]["shadow_luna_only"])
        self.assertEqual(1,view["provider"]["fallback_answered"])
        self.assertEqual(25,view["provider"]["input_tokens"])
        self.assertNotIn("custom-secret",json.dumps(view))
        self.assertNotIn("do-not-expose",json.dumps(view))
        self.assertNotIn(b"do-not-expose",self.checkpoint.payload)

    def test_balanced_route_and_failure_counts_are_allowlisted(self):
        self.path.write_bytes(
            self.row(self.now,mode="balanced",rerank_route="local_then_provider",degraded=True,
                     rerank_failure_code="deadline_exhausted",degraded_reasons="rerank_timeout")
            + self.row(self.now,mode="balanced",rerank_route="secret",rerank_failure_code="private")
        )
        stats=self.compare()["traffic_windows"]["release_24h"]["balanced"]
        self.assertEqual(1,stats["local_then_provider"])
        self.assertEqual(1,stats["local_then_provider_timeout"])
        self.assertNotIn("secret",json.dumps(stats))
        self.assertNotIn("private",json.dumps(stats))

    def test_clock_rollback_boundary_future_and_out_of_order_records(self):
        self.path.write_bytes(
            self.row(self.old, ok=False)
            + self.row(self.now - timedelta(hours=24), ok=False)
            + self.row(self.now + timedelta(hours=1), ok=False)
            + self.row(self.old)
            + self.row(self.now, ts="", timestamp_utc=self.now.isoformat())
        )
        self.compare()
        self.compare(self.now + timedelta(minutes=1))
        self.compare(self.now + timedelta(hours=2))
        self.compare(self.now + timedelta(days=4))
        self.compare(self.old)

    def test_truncation_rotation_same_size_edits_and_partial_lines(self):
        row = self.row(self.old)
        self.path.write_bytes(row * 25 + b"\xff{\r\n" + row.rstrip())
        self.compare()
        with self.path.open("ab") as output:
            output.write(b"broken\n" + row)
        self.assertEqual(self.compare()["tool_calls"]["total"], 26)
        with self.path.open("r+b") as output:
            output.seek(len(row) * 12)
            output.write(self.row(self.old, duration_ms=98))
        self.compare()
        self.path.write_bytes(row)
        self.compare()
        self.path.rename(self.path.with_suffix(".old"))
        self.path.write_bytes(self.row(self.old, duration_ms=56) * 2)
        self.compare()
        self.path.unlink()
        self.assertEqual(self.compare()["tool_calls"]["total"], 0)

    def test_worker_keeps_checkpoint_out_of_public_report_and_vault(self):
        self.path.write_bytes(self.row(self.old, query="private") * 30)
        with patch.object(metrics_report, "_INLINE_BYTES", 1):
            first = metrics_report.read_metrics(self.root)
            with self.path.open("ab") as output:
                output.write(self.row(self.now))
            second = metrics_report.read_metrics(self.root)
        self.assertEqual(second["tool_calls"]["total"], first["tool_calls"]["total"] + 1)
        self.assertEqual(second.keys(), metrics.metrics_status(self.root).keys())
        self.assertNotIn("private", json.dumps(second))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
