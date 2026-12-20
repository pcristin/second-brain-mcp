"""Policy tests for public service health classification."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from second_brain_mcp.health_policy import classify_health


def classify(**overrides):
    inputs = {
        "retrieval_available": True,
        "retrieval_fresh": True,
        "pending_embeddings": 0,
        "missing_config": False,
        "backup": {
            "configured": True,
            "restore_ready": True,
            "age_seconds": 60,
            "max_age_seconds": 129600,
            "timestamp_valid": True,
        },
        "slo_status": "passing",
        "connector_ok": True,
    }
    inputs.update(overrides)
    return classify_health(**inputs)


class HealthPolicyTests(unittest.TestCase):
    def test_retry_wait_deadline_recovers_only_within_bounded_window(self):
        from second_brain_mcp.health_policy import health_attention
        now = datetime(2026, 10, 19, tzinfo=timezone.utc)
        for delta, recovering in ((300, True), (960, True), (961, False), (-1, False)):
            with self.subTest(delta=delta):
                queue = {'retry_wait': 1, 'next_attempt_at': (now+timedelta(seconds=delta)).isoformat(),
                         'recent': []}
                result = health_attention(['vectors_pending'], queue, now=now)
                self.assertEqual(result['action_required'], not recovering)
                self.assertEqual(result['recovering_reasons'], ['vectors_pending'] if recovering else [])
        result = health_attention(['vectors_pending'], {'retry_wait': 0, 'recent': [
            {'status':'failed', 'updated_at': now.isoformat()}]}, now=now)
        self.assertTrue(result['action_required'])
        result = health_attention(['vectors_pending'], {'retry_wait': 1, 'failed': 1,
            'next_attempt_at': (now+timedelta(seconds=300)).isoformat(), 'recent': []}, now=now)
        self.assertFalse(result['action_required'])  # old failures do not cancel scheduled recovery

    def test_default_backup_age_budget_is_valid(self):
        from second_brain_mcp import health_policy

        helper = getattr(health_policy, "backup_age_limit", None)
        self.assertTrue(callable(helper))
        self.assertEqual(helper(None), (129600, True))

    def test_invalid_backup_age_budget_uses_default_and_reports_error(self):
        from second_brain_mcp import health_policy

        helper = getattr(health_policy, "backup_age_limit", None)
        self.assertTrue(callable(helper))
        self.assertEqual(helper("0"), (129600, False))
        self.assertEqual(helper("not-a-number"), (129600, False))

    def test_small_future_backup_timestamp_clamps_to_zero(self):
        from second_brain_mcp import health_policy

        now = datetime(2026, 9, 23, 12, 0, tzinfo=timezone.utc)
        created_at = (now + timedelta(seconds=120)).isoformat()

        helper = getattr(health_policy, "backup_timestamp_age", None)
        self.assertTrue(callable(helper))
        self.assertEqual(helper(created_at, now), (0, True))

    def test_invalid_backup_timestamp_is_not_replaced_with_archive_time(self):
        from second_brain_mcp import health_policy

        now = datetime(2026, 9, 23, 12, 0, tzinfo=timezone.utc)
        helper = getattr(health_policy, "backup_timestamp_age", None)

        self.assertTrue(callable(helper))
        self.assertEqual(helper("malformed", now), (None, False))
        self.assertEqual(
            helper(
                (now + timedelta(seconds=301)).isoformat(),
                now,
            ),
            (None, False),
        )

    def test_stale_backup_is_degraded_but_service_remains_available(self):
        result = classify(
            backup={
                "configured": True,
                "restore_ready": True,
                "age_seconds": 129601,
                "max_age_seconds": 129600,
                "timestamp_valid": True,
            }
        )

        self.assertEqual(result["status"], "degraded")
        self.assertTrue(result["available"])
        self.assertIn("backup_stale", result["reasons"])

    def test_backup_at_age_limit_is_fresh(self):
        result = classify(
            backup={
                "configured": True,
                "restore_ready": True,
                "age_seconds": 129600,
                "max_age_seconds": 129600,
                "timestamp_valid": True,
            }
        )

        self.assertEqual(result["status"], "healthy")
        self.assertTrue(result["available"])
        self.assertEqual(result["reasons"], [])

    def test_configured_backup_without_restore_ready_archive_degrades(self):
        result = classify(
            backup={
                "configured": True,
                "restore_ready": False,
                "age_seconds": None,
                "max_age_seconds": 129600,
                "timestamp_valid": False,
            }
        )

        self.assertEqual(result["status"], "degraded")
        self.assertTrue(result["available"])
        self.assertIn("backup_missing", result["reasons"])

    def test_invalid_backup_timestamp_degrades(self):
        result = classify(
            backup={
                "configured": True,
                "restore_ready": True,
                "age_seconds": None,
                "max_age_seconds": 129600,
                "timestamp_valid": False,
            }
        )

        self.assertEqual(result["status"], "degraded")
        self.assertTrue(result["available"])
        self.assertIn("backup_timestamp_invalid", result["reasons"])

    def test_disabled_backup_does_not_degrade_otherwise_healthy_service(self):
        result = classify(
            backup={
                "configured": False,
                "restore_ready": False,
                "age_seconds": None,
                "max_age_seconds": 129600,
                "timestamp_valid": False,
            }
        )

        self.assertEqual(result["status"], "healthy")
        self.assertTrue(result["available"])
        self.assertEqual(result["reasons"], [])

    def test_future_backup_age_is_not_fresh(self):
        result = classify(
            backup={
                "configured": True,
                "restore_ready": True,
                "age_seconds": -301,
                "max_age_seconds": 129600,
                "timestamp_valid": True,
            }
        )

        self.assertIn("backup_timestamp_invalid", result["reasons"])

    def test_stale_usable_retrieval_is_degraded_and_available(self):
        result = classify(retrieval_fresh=False)

        self.assertEqual(result["status"], "degraded")
        self.assertTrue(result["available"])
        self.assertIn("retrieval_stale", result["reasons"])

    def test_unusable_core_retrieval_is_unhealthy_and_unavailable(self):
        result = classify(retrieval_available=False, retrieval_fresh=False)

        self.assertEqual(result["status"], "unhealthy")
        self.assertFalse(result["available"])
        self.assertIn("retrieval_unavailable", result["reasons"])

    def test_pending_vectors_and_missing_configuration_degrade(self):
        result = classify(pending_embeddings=3, missing_config=True)

        self.assertEqual(result["status"], "degraded")
        self.assertTrue(result["available"])
        self.assertIn("vectors_pending", result["reasons"])
        self.assertIn("embedding_config_missing", result["reasons"])

    def test_failed_connector_and_slo_degrade(self):
        result = classify(connector_ok=False, slo_status="failing")

        self.assertEqual(result["status"], "degraded")
        self.assertTrue(result["available"])
        self.assertIn("connector_unavailable", result["reasons"])
        self.assertIn("slo_failing", result["reasons"])

    def test_low_traffic_alone_is_not_degradation(self):
        result = classify(slo_status="insufficient_data")

        self.assertEqual(result["status"], "healthy")
        self.assertTrue(result["available"])
        self.assertEqual(result["reasons"], [])

    def test_low_traffic_does_not_mask_a_real_fault(self):
        result = classify(slo_status="insufficient_data", retrieval_fresh=False)
        self.assertEqual(result["status"], "degraded")
        self.assertEqual(result["reasons"], ["retrieval_stale"])

    def test_failed_or_unrecognized_slo_still_degrades_health(self):
        for state, reason in (("failing", "slo_failing"), ("unknown", "slo_status_unknown")):
            with self.subTest(state=state):
                result = classify(slo_status=state)
                self.assertEqual(result["status"], "degraded")
                self.assertEqual(result["reasons"], [reason])


class ReleaseIdentityTests(unittest.TestCase):
    def test_release_identity_ignores_wiki_commits_and_tracks_runtime_inputs(self):
        import subprocess
        import tempfile
        from pathlib import Path

        from second_brain_mcp.release_identity import release_id

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "second_brain_mcp" / "runtime.py"
            runtime.parent.mkdir()
            runtime.write_text("VERSION = 1\n", encoding="utf-8")
            lockfile = root / "uv.lock"
            lockfile.write_text("package = 1\n", encoding="utf-8")

            def git(*args: str) -> None:
                subprocess.run(
                    ["git", "-C", str(root), *args],
                    check=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )

            git("init", "--quiet")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            git("add", "second_brain_mcp/runtime.py", "uv.lock")
            git("commit", "--quiet", "-m", "runtime baseline")
            original = release_id(root)

            wiki = root / "wiki" / "decision.md"
            wiki.parent.mkdir()
            wiki.write_text("A memory-only update.\n", encoding="utf-8")
            git("add", "wiki/decision.md")
            git("commit", "--quiet", "-m", "wiki-only update")
            self.assertEqual(release_id(root), original)

            runtime.write_text("VERSION = 2\n", encoding="utf-8")
            after_runtime_edit = release_id(root)
            self.assertNotEqual(after_runtime_edit, original)

            lockfile.write_text("package = 2\n", encoding="utf-8")
            self.assertNotEqual(release_id(root), after_runtime_edit)

    def test_release_identity_hashes_runtime_inputs_without_git(self):
        import tempfile
        from pathlib import Path

        from second_brain_mcp.release_identity import release_id

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / "second_brain_mcp" / "runtime.py"
            runtime.parent.mkdir()
            runtime.write_text("VERSION = 1\n", encoding="utf-8")
            lockfile = root / "uv.lock"
            lockfile.write_text("package = 1\n", encoding="utf-8")

            original = release_id(root)
            wiki_page = root / "wiki" / "decision.md"
            wiki_page.parent.mkdir()
            wiki_page.write_text("A wiki-only update.\n", encoding="utf-8")
            self.assertEqual(release_id(root), original)

            runtime.write_text("VERSION = 2\n", encoding="utf-8")
            after_runtime_edit = release_id(root)
            self.assertNotEqual(after_runtime_edit, original)

            lockfile.write_text("package = 2\n", encoding="utf-8")
            self.assertNotEqual(release_id(root), after_runtime_edit)

    def test_current_release_identity_uses_loaded_runtime_not_vault_root(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from second_brain_mcp import release_identity

        with tempfile.TemporaryDirectory() as runtime_temp:
            runtime_root = Path(runtime_temp)
            package = runtime_root / "second_brain_mcp"
            package.mkdir()
            loaded_module = package / "release_identity.py"
            loaded_module.write_text("# simulated loaded module\n", encoding="utf-8")
            (package / "runtime.py").write_text("VERSION = 1\n", encoding="utf-8")
            (runtime_root / "uv.lock").write_text("package = 1\n", encoding="utf-8")

            with tempfile.TemporaryDirectory() as data_temp:
                vault_a = Path(data_temp) / "vault-a"
                vault_b = Path(data_temp) / "vault-b"
                vault_a.mkdir()
                vault_b.mkdir()
                (vault_a / "wiki.md").write_text("A\n", encoding="utf-8")
                (vault_b / "wiki.md").write_text("B\n", encoding="utf-8")

                with patch.object(release_identity, "__file__", str(loaded_module)):
                    release_identity._release_id_for_started_process.cache_clear()
                    try:
                        current_a = release_identity.current_release_id(vault_a)
                        current_b = release_identity.current_release_id(vault_b)
                    finally:
                        release_identity._release_id_for_started_process.cache_clear()

                self.assertEqual(current_a, current_b)
                self.assertEqual(current_a, release_identity.release_id(runtime_root))
                self.assertNotIn(str(vault_a), current_a)

                (package / "runtime.py").write_text(
                    "VERSION = 2\n", encoding="utf-8"
                )
                with patch.object(release_identity, "__file__", str(loaded_module)):
                    release_identity._release_id_for_started_process.cache_clear()
                    try:
                        after_runtime_change = release_identity.current_release_id(
                            vault_a
                        )
                    finally:
                        release_identity._release_id_for_started_process.cache_clear()
                self.assertNotEqual(after_runtime_change, current_a)


if __name__ == "__main__":
    unittest.main()
