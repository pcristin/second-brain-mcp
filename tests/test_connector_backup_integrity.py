"""Backup containment tests for connector replay evidence."""

from __future__ import annotations

import json
import tarfile

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class ConnectorBackupIntegrityTests(VaultTestCase):
    def test_backup_includes_operation_history_and_restores_its_blobs(self):
        from scripts import backup_second_brain

        _temp_dir, root = self.make_root()
        record = root / "raw" / "memory-operations" / "op-1" / "before" / "abc.bin"
        record.parent.mkdir(parents=True)
        record.write_bytes(b"prior canonical bytes\n")
        manifest = record.parents[1] / "manifest.json"
        manifest.write_text('{"operation_id":"op-1"}\n', encoding="utf-8")

        archive = backup_second_brain.create_backup(
            root,
            root / "backups",
            service_unit=None,
        )
        restored = root.parent / "restored-vault"
        backup_second_brain.restore_backup(archive, restored)

        with tarfile.open(archive, "r:gz") as tar:
            names = set(tar.getnames())
        self.assertIn("raw/memory-operations/op-1/manifest.json", names)
        self.assertIn("raw/memory-operations/op-1/before/abc.bin", names)
        self.assertEqual(
            (restored / "raw/memory-operations/op-1/before/abc.bin").read_bytes(),
            b"prior canonical bytes\n",
        )

    def test_backup_rejects_allowlisted_directory_symlink(self):
        from scripts import backup_second_brain

        _temp_dir, root = self.make_root()
        private = root / "raw" / "private"
        private.mkdir(parents=True)
        secret = private / "secret.json"
        secret.write_text(
            '{"private":"must-not-enter-backup"}\n',
            encoding="utf-8",
        )
        events = root / "raw" / "events"
        events.symlink_to(private, target_is_directory=True)

        archive = backup_second_brain.create_backup(
            root,
            root / "backups",
            service_unit=None,
        )

        with tarfile.open(archive, "r:gz") as tar:
            names = tar.getnames()
        self.assertNotIn("raw/events/secret.json", names)
        self.assertNotIn(b"must-not-enter-backup", archive.read_bytes())

    def test_backup_excludes_symlinked_event_envelope_and_verifies(self):
        from scripts import backup_second_brain
        from second_brain_mcp.connector_events import (
            accepted_envelope,
            accepted_event_rel,
            connector_projection_paths,
            normalize_event,
        )

        _temp_dir, root = self.make_root()
        event = normalize_event(
            {
                "connector": "gmail",
                "event_id": "message-1",
                "event_type": "message.received",
                "observed_at": "2026-07-20T18:00:00Z",
                "title": "Connector message",
                "content": "Durable external evidence.",
            }
        )
        received_at = "2026-07-20T19:00:00Z"
        raw_path, summary_path = connector_projection_paths(
            event,
            received_at,
        )
        envelope = accepted_envelope(
            event,
            raw_path=raw_path,
            summary_path=summary_path,
            received_at=received_at,
        )
        outside = root.parent / "outside-envelope.json"
        outside.write_text(json.dumps(envelope), encoding="utf-8")
        event_rel = accepted_event_rel(event)
        event_path = root / event_rel
        event_path.parent.mkdir(parents=True, exist_ok=True)
        event_path.symlink_to(outside)

        archive = backup_second_brain.create_backup(
            root,
            root / "backups",
            service_unit=None,
        )
        verification = backup_second_brain.verify_backup(archive)

        self.assertTrue(verification["ok"])
        with tarfile.open(archive, "r:gz") as tar:
            self.assertNotIn(event_rel, tar.getnames())


if __name__ == "__main__":
    unittest.main()
