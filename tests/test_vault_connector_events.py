"""Git-backed connector event workflow tests."""

from __future__ import annotations

import json
import subprocess

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class VaultConnectorEventTests(VaultTestCase):
    def make_git_root(self):
        temp_dir, root = self.make_root()
        (root / ".gitignore").write_text(
            "raw/inbox/**\nraw/sources/**\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(
            ["git", "config", "user.name", "Connector Tests"],
            cwd=root,
            check=True,
        )
        subprocess.run(
            ["git", "config", "user.email", "connector@example.invalid"],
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

    def test_accepts_event_with_one_commit_and_external_projection(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)

        result = vault.ingest_connector_event(**self.event())

        self.assertEqual(result["outcome"], "accepted")
        envelope = json.loads(
            (root / result["event_path"]).read_text(encoding="utf-8")
        )
        summary = (root / result["summary_path"]).read_text(
            encoding="utf-8"
        )
        self.assertEqual(envelope["raw_path"], result["raw_path"])
        self.assertEqual(envelope["summary_path"], result["summary_path"])
        self.assertNotIn("content", envelope)
        self.assertIn("connector_event_key:", summary)
        self.assertIn("trust_zone: external", summary)
        self.assertTrue(result["commit"]["committed"])
        changed = subprocess.run(
            ["git", "show", "--pretty=", "--name-only", "HEAD"],
            cwd=root,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.splitlines()
        self.assertIn(result["event_path"], changed)
        self.assertIn(result["summary_path"], changed)
        self.assertNotIn(result["raw_path"], changed)
        self.assertTrue((root / result["raw_path"]).is_file())
        ignored = subprocess.run(
            ["git", "check-ignore", "-q", "--", result["raw_path"]],
            cwd=root,
            check=False,
        )
        self.assertEqual(ignored.returncode, 0)

    def test_same_payload_is_duplicate_without_commit_or_refresh(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        first = vault.ingest_connector_event(**self.event())
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()

        second = vault.ingest_connector_event(**self.event())

        self.assertEqual(second["outcome"], "duplicate")
        self.assertEqual(second["event_path"], first["event_path"])
        self.assertEqual(second["commit"], {})
        self.assertEqual(second["embedding_refresh"], {})
        self.assertEqual(
            subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=root,
                text=True,
                capture_output=True,
                check=True,
            ).stdout.strip(),
            head,
        )

    def test_identity_collision_is_quarantined_without_body(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        vault.ingest_connector_event(**self.event(content="first body"))

        result = vault.ingest_connector_event(
            **self.event(content="second private body")
        )

        self.assertEqual(result["outcome"], "quarantined")
        self.assertEqual(
            result["quarantine_reason"],
            "event_id_payload_conflict",
        )
        text = (root / result["event_path"]).read_text(encoding="utf-8")
        self.assertNotIn("second private body", text)
        self.assertNotIn("thread-1", text)
        self.assertEqual(result["raw_path"], "")
        self.assertEqual(result["summary_path"], "")

    def test_sensitive_event_is_quarantined_without_rejected_body(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)

        result = vault.ingest_connector_event(
            **self.event(content="api_key=abc123")
        )

        self.assertEqual(result["outcome"], "quarantined")
        self.assertEqual(
            result["quarantine_reason"],
            "sensitive_content",
        )
        text = (root / result["event_path"]).read_text(encoding="utf-8")
        self.assertNotIn("api_key", text)
        self.assertNotIn("abc123", text)
        self.assertFalse((root / "raw" / "sources").exists())

    def test_same_quarantine_retry_is_idempotent(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        first = vault.ingest_connector_event(
            **self.event(content_type="application/octet-stream")
        )
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()

        second = vault.ingest_connector_event(
            **self.event(content_type="application/octet-stream")
        )

        self.assertEqual(second["outcome"], "quarantined")
        self.assertEqual(second["event_path"], first["event_path"])
        self.assertEqual(second["commit"], {})
        self.assertEqual(
            subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=root,
                text=True,
                capture_output=True,
                check=True,
            ).stdout.strip(),
            head,
        )

    def test_failed_git_commit_rolls_back_new_event_projection(self):
        from second_brain_mcp.vault import Vault

        class FailingCommitVault(Vault):
            def _git_commit(self, rel_paths, message):
                return {
                    "committed": False,
                    "reason": "injected commit failure",
                }

        _temp_dir, root = self.make_git_root()
        vault = FailingCommitVault(root, write_enabled=True)

        with self.assertRaisesRegex(RuntimeError, "commit failed"):
            vault.ingest_connector_event(**self.event())

        self.assertFalse((root / "raw" / "events").exists())
        self.assertFalse((root / "raw" / "sources").exists())
        self.assertFalse((root / "wiki" / "sources").exists())
        self.assertEqual(
            (root / "wiki" / "log.md").read_text(encoding="utf-8"),
            "# Log\n",
        )
        status = subprocess.run(
            ["git", "status", "--short"],
            cwd=root,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.splitlines()
        relevant = [
            line
            for line in status
            if ".second-brain-cache/" not in line
        ]
        self.assertEqual(relevant, [])

    def test_precommit_exception_rolls_back_accepted_and_quarantine_files(self):
        from second_brain_mcp.vault import Vault

        class FailingLogVault(Vault):
            def _append_log(self, operation, title, updated_paths):
                raise OSError("injected log failure")

        for content in ("ordinary evidence", "api_key=abc123"):
            with self.subTest(content=content):
                _temp_dir, root = self.make_git_root()
                vault = FailingLogVault(root, write_enabled=True)

                with self.assertRaisesRegex(OSError, "log failure"):
                    vault.ingest_connector_event(
                        **self.event(content=content)
                    )

                self.assertFalse((root / "raw" / "events").exists())
                self.assertFalse(
                    (
                        root
                        / "raw"
                        / "quarantine"
                        / "connector-events"
                    ).exists()
                )
                self.assertFalse((root / "raw" / "sources").exists())
                self.assertFalse((root / "wiki" / "sources").exists())

    def test_status_is_private_safe_and_missing_identity_is_explicit(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        accepted = vault.ingest_connector_event(
            **self.event(
                content="private connector body",
                metadata={"private_note": "private metadata value"},
            )
        )

        status = vault.connector_event_status("gmail", "message-1")
        missing = vault.connector_event_status("gmail", "missing")

        self.assertTrue(status["found"])
        self.assertEqual(status["status"], "accepted")
        self.assertEqual(status["event_path"], accepted["event_path"])
        encoded = json.dumps(status)
        self.assertNotIn("private connector body", encoded)
        self.assertNotIn("private metadata value", encoded)
        self.assertFalse(missing["found"])
        self.assertEqual(missing["status"], "missing")
        self.assertEqual(missing["schema_version"], "1")
        self.assertEqual(missing["projection_version"], "1")

    def test_replay_is_noop_when_projection_is_intact(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        accepted = vault.ingest_connector_event(**self.event())
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()

        result = vault.replay_connector_event("gmail", "message-1")

        self.assertEqual(result["outcome"], "already_applied")
        self.assertEqual(result["event_path"], accepted["event_path"])
        self.assertEqual(result["commit"], {})
        self.assertEqual(
            subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=root,
                text=True,
                capture_output=True,
                check=True,
            ).stdout.strip(),
            head,
        )

    def test_title_whitespace_is_canonical_and_replayable(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)

        accepted = vault.ingest_connector_event(
            **self.event(title="Useful   connector\nmessage")
        )
        envelope = json.loads(
            (root / accepted["event_path"]).read_text(encoding="utf-8")
        )
        replay = vault.replay_connector_event("gmail", "message-1")

        self.assertEqual(envelope["title"], "Useful connector message")
        self.assertEqual(replay["outcome"], "already_applied")

    def test_replay_repairs_summary_with_unsafe_trust_markers(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        accepted = vault.ingest_connector_event(**self.event())
        summary_path = root / accepted["summary_path"]
        tampered = summary_path.read_text(encoding="utf-8").replace(
            "trust_zone: external",
            "trust_zone: canonical",
        ).replace(
            "review_required: true",
            "review_required: false",
        )
        summary_path.write_text(tampered, encoding="utf-8")

        result = vault.replay_connector_event("gmail", "message-1")

        self.assertEqual(result["outcome"], "replayed")
        repaired = summary_path.read_text(encoding="utf-8")
        self.assertIn("trust_zone: external", repaired)
        self.assertIn("review_required: true", repaired)

    def test_replay_rejects_tampered_envelope_paths(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        accepted = vault.ingest_connector_event(**self.event())
        event_path = root / accepted["event_path"]
        envelope = json.loads(event_path.read_text(encoding="utf-8"))
        outside = root.parent / "connector-path-escape.md"
        outside.unlink(missing_ok=True)
        envelope["summary_path"] = str(outside)
        event_path.write_text(json.dumps(envelope), encoding="utf-8")

        with self.assertRaises(ValueError):
            vault.replay_connector_event("gmail", "message-1")

        self.assertFalse(outside.exists())

    def test_replay_repairs_missing_summary_from_retained_raw_body(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        accepted = vault.ingest_connector_event(**self.event())
        (root / accepted["summary_path"]).unlink()

        result = vault.replay_connector_event("gmail", "message-1")

        self.assertEqual(result["outcome"], "replayed")
        self.assertTrue((root / accepted["summary_path"]).exists())
        summary = (root / accepted["summary_path"]).read_text(
            encoding="utf-8"
        )
        self.assertIn("connector_event_key:", summary)
        self.assertTrue(result["commit"]["committed"])

    def test_replay_refuses_missing_source_body(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        accepted = vault.ingest_connector_event(**self.event())
        (root / accepted["raw_path"]).unlink()

        result = vault.replay_connector_event("gmail", "message-1")

        self.assertEqual(result["outcome"], "not_replayable")
        self.assertEqual(result["reason"], "source_body_unavailable")
        self.assertEqual(result["commit"], {})

    def test_replay_refuses_quarantined_event(self):
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        quarantined = vault.ingest_connector_event(
            **self.event(content="api_key=abc123")
        )

        result = vault.replay_connector_event("gmail", "message-1")

        self.assertEqual(result["outcome"], "not_replayable")
        self.assertEqual(result["reason"], "quarantined")
        self.assertEqual(result["event_path"], quarantined["event_path"])
        self.assertEqual(result["commit"], {})

    def test_replay_precommit_exception_restores_missing_projection(self):
        from second_brain_mcp.vault import Vault

        class FailingLogVault(Vault):
            def _append_log(self, operation, title, updated_paths):
                raise OSError("injected replay log failure")

        _temp_dir, root = self.make_git_root()
        accepted = Vault(
            root,
            write_enabled=True,
        ).ingest_connector_event(**self.event())
        summary_path = root / accepted["summary_path"]
        summary_path.unlink()
        before_index = (root / "wiki" / "sources" / "index.md").read_bytes()
        before_log = (root / "wiki" / "log.md").read_bytes()

        with self.assertRaisesRegex(OSError, "replay log failure"):
            FailingLogVault(
                root,
                write_enabled=True,
            ).replay_connector_event("gmail", "message-1")

        self.assertFalse(summary_path.exists())
        self.assertEqual(
            (root / "wiki" / "sources" / "index.md").read_bytes(),
            before_index,
        )
        self.assertEqual((root / "wiki" / "log.md").read_bytes(), before_log)

    def test_rollback_reports_git_index_cleanup_failure(self):
        from unittest import mock

        from second_brain_mcp.file_rollback import rollback_files

        _temp_dir, root = self.make_root()
        (root / ".git").mkdir()
        target = root / "wiki" / "log.md"
        target.write_text("changed\n", encoding="utf-8")
        tracked = subprocess.CompletedProcess(
            args=["git", "ls-files"],
            returncode=0,
            stdout="wiki/log.md\n",
            stderr="",
        )
        failed = subprocess.CompletedProcess(
            args=["git", "add"],
            returncode=1,
            stdout="",
            stderr="index failure",
        )

        with mock.patch(
            "second_brain_mcp.file_rollback.subprocess.run",
            side_effect=[tracked, failed],
        ):
            with self.assertRaisesRegex(RuntimeError, "Git index"):
                rollback_files(
                    root,
                    {"wiki/log.md": b"# Log\n"},
                )

        self.assertEqual(target.read_bytes(), b"# Log\n")


if __name__ == "__main__":
    unittest.main()
