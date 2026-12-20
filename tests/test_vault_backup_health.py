"""Focused regression tests: backup health."""

import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

try:
    from .second_brain_test_support import FakeOpenAIClient, VaultTestCase
except ImportError:
    from second_brain_test_support import FakeOpenAIClient, VaultTestCase


class VaultBackupHealthTests(VaultTestCase):
    def test_offhost_missing_receipt_reaches_health_without_changing_local_readiness(self):
        from second_brain_mcp.server import Vault
        _temp_dir, root = self.make_root()
        with patch.dict(os.environ, {
            'SECOND_BRAIN_OFFHOST_BACKUP_STATE_DIR': str(root/'missing-delivery'),
            'SECOND_BRAIN_OFFHOST_BACKUP_BUCKET': 'example-backup-bucket',
            'SECOND_BRAIN_OFFHOST_BACKUP_PREFIX': 'second-brain',
        }):
            health = Vault(root).health_status()
        self.assertFalse(health['backup']['offhost']['ok'])
        self.assertFalse(health['backup']['restore_ready'])
        self.assertIn('offhost_backup_receipt_missing', health['backup']['offhost']['reasons'])

    def test_stale_configured_backup_degrades_without_changing_legacy_ok(self):
        from scripts.backup_second_brain import BACKUP_FORMAT_VERSION
        from second_brain_mcp.server import Vault

        class StaleBackupVault(Vault):
            @staticmethod
            def _backup_manifest(_archive):
                return {
                    "created_at": "2020-01-01T00:00:00Z",
                    "format_version": BACKUP_FORMAT_VERSION,
                    "files": [{"path": "wiki/projects/alpha.md"}],
                }

        _temp_dir, root = self.make_root()
        page = root / "wiki" / "projects" / "alpha.md"
        page.parent.mkdir(parents=True)
        page.write_text("# Alpha\nA backup-health fixture.\n", encoding="utf-8")
        fake = FakeOpenAIClient()
        vault = StaleBackupVault(root, openai_enabled=True, openai_client=fake)
        vault.reindex_embeddings()
        backup_dir = root / "backups"
        backup_dir.mkdir()
        (backup_dir / "second-brain-backup-fixture.tar.gz").write_bytes(b"fixture")

        old_age = os.environ.get("SECOND_BRAIN_BACKUP_MAX_AGE_SECONDS")
        os.environ["SECOND_BRAIN_BACKUP_MAX_AGE_SECONDS"] = "1800"
        self.addCleanup(
            lambda: os.environ.__setitem__(
                "SECOND_BRAIN_BACKUP_MAX_AGE_SECONDS", old_age
            )
            if old_age is not None
            else os.environ.pop("SECOND_BRAIN_BACKUP_MAX_AGE_SECONDS", None)
        )
        health = vault.health_status()

        self.assertTrue(health["backup"]["configured"])
        self.assertTrue(health["backup"]["restore_ready"])
        self.assertEqual(health["backup"].get("max_age_seconds"), 1800)
        self.assertTrue(health["backup"].get("timestamp_valid"))
        self.assertGreater(health["backup"].get("age_seconds", 0), 1800)
        self.assertTrue(health["ok"])
        self.assertEqual(health.get("status"), "degraded")
        self.assertTrue(health.get("available"))
        self.assertIn("backup_stale", health.get("reasons", []))

    def test_backup_future_timestamp_is_invalid_beyond_tolerance(self):
        from scripts.backup_second_brain import BACKUP_FORMAT_VERSION
        from second_brain_mcp.server import Vault

        class FutureBackupVault(Vault):
            @staticmethod
            def _backup_manifest(_archive):
                future = datetime.now(timezone.utc) + timedelta(seconds=301)
                return {
                    "created_at": future.isoformat(),
                    "format_version": BACKUP_FORMAT_VERSION,
                    "files": [{"path": "wiki/projects/alpha.md"}],
                }

        _temp_dir, root = self.make_root()
        backup_dir = root / "backups"
        backup_dir.mkdir()
        (backup_dir / "second-brain-backup-fixture.tar.gz").write_bytes(b"fixture")

        backup = FutureBackupVault(root)._backup_health_status()

        self.assertFalse(backup.get("timestamp_valid", True))
        self.assertIsNone(backup.get("age_seconds", 0))

    def test_health_status_reports_latest_backup_manifest_readiness(self):
        from scripts import backup_second_brain
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "projects" / "alpha.md").write_text(
            "# Alpha\nAlpha backup health target.\n",
            encoding="utf-8",
        )
        Vault(root).rebuild_retrieval_index()
        archive = backup_second_brain.create_backup(root, root / "backups", service_unit=None)

        status = Vault(root).health_status()

        self.assertTrue(status["backup"]["configured"])
        self.assertTrue(status["backup"]["ok"])
        self.assertTrue(status["backup"]["restore_ready"])
        self.assertEqual(status["backup"]["archive_count"], 1)
        self.assertEqual(status["backup"]["latest_archive"], archive.name)
        self.assertEqual(status["backup"]["format_version"], backup_second_brain.BACKUP_FORMAT_VERSION)
        self.assertGreater(status["backup"]["file_count"], 0)
        self.assertGreaterEqual(status["backup"]["latest_age_seconds"], 0)


if __name__ == "__main__":
    import unittest

    unittest.main()
