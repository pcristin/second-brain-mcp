"""Adversarial integrity tests for connector event projections."""

from __future__ import annotations

import subprocess
from unittest import mock

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class ConnectorEventIntegrityTests(VaultTestCase):
    def make_git_root(self):
        temp_dir, root = self.make_root()
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(
            ["git", "config", "user.name", "Connector Tests"],
            cwd=root,
            check=True,
        )
        subprocess.run(
            [
                "git",
                "config",
                "user.email",
                "connector@example.invalid",
            ],
            cwd=root,
            check=True,
        )
        subprocess.run(["git", "add", "."], cwd=root, check=True)
        subprocess.run(
            ["git", "commit", "-q", "-m", "baseline"],
            cwd=root,
            check=True,
        )
        return temp_dir, root

    @staticmethod
    def event(**overrides):
        event = {
            "connector": "gmail",
            "event_id": "message-1",
            "event_type": "message.received",
            "observed_at": "2026-07-20T18:00:00Z",
            "title": "Connector message",
            "content": "Durable external evidence.",
            "content_type": "text/plain",
            "source_uri": "https://example.invalid/message-1",
            "source_path": "",
            "privacy": "personal",
            "metadata": {"thread_id": "thread-1"},
        }
        event.update(overrides)
        return event

    def test_ingest_rejects_projection_symlink_without_touching_target(self):
        from second_brain_mcp.connector_events import (
            connector_projection_paths,
            normalize_event,
        )
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        event = self.event()
        received_at = "2026-07-20T19:00:00Z"
        raw_rel, _summary_rel = connector_projection_paths(
            normalize_event(event),
            received_at,
        )
        outside = root.parent / "outside.md"
        outside.write_text("outside-before\n", encoding="utf-8")
        raw_path = root / raw_rel
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        raw_path.symlink_to(outside)

        with mock.patch(
            "second_brain_mcp.connector_event_service.utc_now",
            return_value=received_at,
        ):
            with self.assertRaisesRegex(ValueError, "symlink"):
                Vault(root, write_enabled=True).ingest_connector_event(
                    **event
                )

        self.assertTrue(raw_path.is_symlink())
        self.assertEqual(
            outside.read_text(encoding="utf-8"),
            "outside-before\n",
        )

    def test_replay_rejects_retained_source_symlink(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        accepted = vault.ingest_connector_event(**self.event())
        raw_path = root / accepted["raw_path"]
        outside = root.parent / "outside-source.md"
        outside.write_bytes(raw_path.read_bytes())
        raw_path.unlink()
        raw_path.symlink_to(outside)

        with self.assertRaisesRegex(ValueError, "symlink"):
            vault.replay_connector_event("gmail", "message-1")

    def test_replay_rejects_tampered_raw_frontmatter(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        accepted = vault.ingest_connector_event(**self.event())
        raw_path = root / accepted["raw_path"]
        tampered = raw_path.read_text(encoding="utf-8").replace(
            'source_uri: "https://example.invalid/message-1"',
            'source_uri: "https://example.invalid/forged"',
        )
        self.assertNotEqual(
            tampered,
            raw_path.read_text(encoding="utf-8"),
        )
        raw_path.write_text(tampered, encoding="utf-8")

        result = vault.replay_connector_event("gmail", "message-1")

        self.assertEqual(result["outcome"], "not_replayable")
        self.assertEqual(result["reason"], "source_body_unavailable")

    def test_replay_repairs_tampered_summary_body(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        accepted = vault.ingest_connector_event(**self.event())
        summary_path = root / accepted["summary_path"]
        tampered = summary_path.read_text(encoding="utf-8").replace(
            "- Durable external evidence.",
            "- Forged durable claim.",
        )
        self.assertNotEqual(
            tampered,
            summary_path.read_text(encoding="utf-8"),
        )
        summary_path.write_text(tampered, encoding="utf-8")

        result = vault.replay_connector_event("gmail", "message-1")

        self.assertEqual(result["outcome"], "replayed")
        repaired = summary_path.read_text(encoding="utf-8")
        self.assertIn("- Durable external evidence.", repaired)
        self.assertNotIn("- Forged durable claim.", repaired)

    def test_projection_paths_use_full_event_key(self):
        from second_brain_mcp.connector_events import (
            connector_projection_paths,
        )

        shared = "0123456789abcdef"
        first = {
            "connector": "gmail",
            "event_key": shared + ("a" * 48),
            "privacy": "personal",
        }
        second = {
            "connector": "gmail",
            "event_key": shared + ("b" * 48),
            "privacy": "personal",
        }

        first_paths = connector_projection_paths(
            first,
            "2026-07-20T19:00:00Z",
        )
        second_paths = connector_projection_paths(
            second,
            "2026-07-20T19:00:00Z",
        )

        self.assertNotEqual(first_paths, second_paths)
        self.assertIn(first["event_key"], first_paths[0])
        self.assertIn(second["event_key"], second_paths[0])

    def test_status_selects_latest_quarantine_chronologically(self):
        from second_brain_mcp.connector_events import normalize_event
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        candidates = [
            self.event(content=f"api_key=private-{index}")
            for index in range(8)
        ]
        ordered = sorted(
            candidates,
            key=lambda item: normalize_event(item)["payload_hash"],
        )
        later = ordered[0]
        earlier = ordered[-1]
        times = [
            "2026-07-20T19:00:00Z",
            "2026-07-20T19:01:00Z",
        ]
        vault = Vault(root, write_enabled=True)

        with mock.patch(
            "second_brain_mcp.connector_events.utc_now",
            side_effect=times,
        ):
            vault.ingest_connector_event(**earlier)
            latest = vault.ingest_connector_event(**later)

        status = vault.connector_event_status("gmail", "message-1")

        self.assertEqual(status["received_at"], times[-1])
        self.assertEqual(status["payload_hash"], latest["payload_hash"])


if __name__ == "__main__":
    unittest.main()
