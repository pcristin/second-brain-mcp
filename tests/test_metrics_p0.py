from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from second_brain_mcp.metrics import (
    METRICS_LOG_REL,
    metrics_status,
    nearest_rank_percentile,
    record_metric,
)


class P0MetricsTests(unittest.TestCase):
    def test_nearest_rank_percentile(self) -> None:
        self.assertEqual(nearest_rank_percentile([10, 20, 30, 40], 0.50), 20)
        self.assertEqual(nearest_rank_percentile([10, 20, 30, 40], 0.95), 40)
        self.assertEqual(nearest_rank_percentile([], 0.95), 0)

    def test_status_reports_rolling_tool_and_recall_mode_latency(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for duration in (10, 20, 30, 40):
                record_metric(
                    root,
                    "tool_call",
                    tool="recall_context",
                    ok=True,
                    duration_ms=duration,
                    mode="fast",
                )

            status = metrics_status(root)

        tool_latency = status["latency"]["by_tool"]["recall_context"]
        mode_latency = status["latency"]["recall_by_mode"]["fast"]
        self.assertEqual(tool_latency["count"], 4)
        self.assertEqual(tool_latency["p50_ms"], 20)
        self.assertEqual(tool_latency["p95_ms"], 40)
        self.assertEqual(tool_latency["p99_ms"], 40)
        self.assertEqual(mode_latency, tool_latency)

    def test_capture_slo_counts_complete_recordings_and_excludes_partial_results(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for _ in range(98):
                record_metric(root, "tool_call", tool="capture_memory", ok=True, outcome="recorded_unverified")
            # An asynchronous embedding failure does not undo the durable recording.
            record_metric(root, "tool_call", tool="capture_memory", ok=True, outcome="recorded_unverified",
                          degraded=True, degraded_reasons="embedding_refresh_failed")
            record_metric(root, "tool_call", tool="capture_memory", ok=True, outcome="recorded_unverified",
                          degraded=True, degraded_reasons="source_not_committed|embedding_refresh_failed")
            status = metrics_status(root)
            for view in ("current_release", "historical"):
                check = status[view]["slo"]["checks"]["capture.accepted_rate"]
                self.assertEqual((check["samples"], check["observed"], check["state"]), (100, .99, "passing"))
            # A dispatched capture without a terminal outcome still counts as an attempt.
            record_metric(root, "tool_call", tool="capture_memory", ok=False, error_code="tool_unavailable")
            check = metrics_status(root)["slo"]["checks"]["capture.accepted_rate"]
            self.assertEqual((check["samples"], check["state"]), (101, "failing"))

    def test_capture_outcomes_and_recall_degradations_are_counted(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            record_metric(
                root,
                "tool_call",
                tool="capture_memory",
                ok=True,
                duration_ms=12,
                outcome="created",
            )
            record_metric(
                root,
                "tool_call",
                tool="capture_memory",
                ok=True,
                duration_ms=15,
                outcome="routed_review",
            )
            record_metric(
                root,
                "tool_call",
                tool="recall_context",
                ok=True,
                duration_ms=80,
                mode="balanced",
                degraded=True,
                degraded_reasons="embedding_timeout|rerank_skipped",
                cache_status="timeout",
                rerank_status="skipped",
                stage_local_ms=12,
                stage_embedding_ms=68,
            )

            status = metrics_status(root)

        self.assertEqual(status["capture_outcomes"]["total"], 2)
        self.assertEqual(
            status["capture_outcomes"]["by_outcome"],
            {"created": 1, "routed_review": 1},
        )
        self.assertEqual(status["recall_degradations"]["total"], 1)
        self.assertEqual(status["recall_degradations"]["by_mode"], {"balanced": 1})
        self.assertEqual(
            status["recall_degradations"]["by_reason"],
            {"embedding_timeout": 1, "rerank_skipped": 1},
        )
        self.assertEqual(status["query_cache"], {"timeout": 1})
        self.assertEqual(status["reranker"], {"skipped": 1})
        self.assertEqual(
            status["latency"]["recall_stages_by_mode"]["balanced"]["local"]["p95_ms"],
            12,
        )

    def test_metrics_drop_raw_query_and_content_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            record_metric(
                root,
                "tool_call",
                tool="recall_context",
                ok=True,
                duration_ms=10,
                query="private search phrase",
                content="private captured content",
            )

            status = metrics_status(root)
            log_text = (root / METRICS_LOG_REL).read_text(encoding="utf-8")

        serialized = json.dumps(status)
        self.assertNotIn("private search phrase", serialized)
        self.assertNotIn("private captured content", serialized)
        self.assertNotIn("private search phrase", log_text)
        self.assertNotIn("private captured content", log_text)

    def test_connector_outcomes_are_counted_without_private_identity(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            record_metric(
                root,
                "tool_call",
                tool="ingest_connector_event",
                ok=True,
                duration_ms=12,
                connector="gmail",
                outcome="accepted",
                quarantine_reason="",
                event_id="private-message-id",
                title="private title",
                source_uri="https://private.invalid/message",
                metadata={"private_note": "private metadata"},
                content="private content",
            )
            record_metric(
                root,
                "tool_call",
                tool="ingest_connector_event",
                ok=True,
                duration_ms=8,
                connector="gmail",
                outcome="quarantined",
                quarantine_reason="sensitive_content",
            )

            status = metrics_status(root)
            log_text = (root / METRICS_LOG_REL).read_text(
                encoding="utf-8"
            )

        self.assertEqual(
            status["connector_events"],
            {
                "total": 2,
                "by_outcome": {
                    "accepted": 1,
                    "quarantined": 1,
                },
                "by_connector": {"gmail": 2},
                "by_reason": {"sensitive_content": 1},
            },
        )
        encoded = json.dumps(status)
        for private in (
            "private-message-id",
            "private title",
            "private.invalid",
            "private metadata",
            "private content",
        ):
            self.assertNotIn(private, encoded)
            self.assertNotIn(private, log_text)

    def test_metric_records_include_release_identity_and_utc_timestamp(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            record_metric(root, "tool_call", tool="recall_context", duration_ms=10)
            record = json.loads(
                (root / METRICS_LOG_REL).read_text(encoding="utf-8").splitlines()[0]
            )

        self.assertTrue(record.get("release_id"))
        timestamp = datetime.fromisoformat(record["ts"].replace("Z", "+00:00"))
        self.assertIsNotNone(timestamp.tzinfo)
        self.assertEqual(timestamp.utcoffset(), timedelta(0))

    def test_current_release_window_is_bounded_and_excludes_legacy_records(self):
        from second_brain_mcp.release_identity import current_release_id

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            current_release = current_release_id(root)
            now = datetime.now(timezone.utc).replace(microsecond=0)
            legacy = {
                "event": "tool_call",
                "ts": now.isoformat(),
                "tool": "legacy_tool",
                "duration_ms": 7,
                "ok": True,
            }
            expired = {
                "event": "tool_call",
                "ts": (now - timedelta(hours=25)).isoformat(),
                "release_id": current_release,
                "tool": "recall_context",
                "mode": "fast",
                "duration_ms": 8,
                "ok": True,
            }
            records = [legacy, expired]
            for index in range(1002):
                records.append(
                    {
                        "event": "tool_call",
                        "ts": (now - timedelta(seconds=1001 - index)).isoformat(),
                        "release_id": current_release,
                        "tool": "recall_context",
                        "mode": "fast",
                        "duration_ms": index,
                        "ok": True,
                    }
                )
            metrics_path = root / METRICS_LOG_REL
            metrics_path.parent.mkdir(parents=True)
            metrics_path.write_text(
                "".join(json.dumps(record) + "\n" for record in records),
                encoding="utf-8",
            )

            status = metrics_status(root)

        current = status.get("current_release", {})
        latency = current.get("latency", {})
        by_tool = latency.get("by_tool", {})
        by_mode = latency.get("recall_by_mode", {})
        tool = by_tool.get("recall_context", {})
        mode = by_mode.get("fast", {})
        self.assertEqual(current.get("release_id"), current_release)
        self.assertEqual(current.get("window_seconds"), 86400)
        self.assertEqual(current.get("sample_count"), 1000)
        self.assertEqual(tool.get("count"), 1000)
        self.assertEqual(tool.get("earliest_utc"), (now - timedelta(seconds=999)).isoformat())
        self.assertEqual(tool.get("latest_utc"), now.isoformat())
        self.assertEqual(mode.get("count"), 1000)
        self.assertNotIn("legacy_tool", by_tool)
        self.assertIn(
            "legacy_tool",
            status.get("historical", {}).get("latency", {}).get("by_tool", {}),
        )


if __name__ == "__main__":
    unittest.main()
