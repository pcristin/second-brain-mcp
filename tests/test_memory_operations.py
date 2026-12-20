from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from second_brain_mcp.memory_operations import (
    FileChange,
    apply_operation,
    recover_operations,
    undo_operation,
)
from second_brain_mcp.vault import Vault


class SimulatedCrash(BaseException):
    pass


class MemoryOperationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "vault"
        self.root.mkdir()
        self.git("init", "-q", "--initial-branch=main")
        self.git("config", "user.name", "Test User")
        self.git("config", "user.email", "test@example.invalid")
        self.page = self.root / "wiki" / "decision.md"
        self.page.parent.mkdir(parents=True)
        self.before = (
            b"---\ntitle: Existing decision\ntype: decision\nstatus: active\n---\n"
            b"The first rule.\n"
        )
        self.page.write_bytes(self.before)
        self.git("add", "wiki/decision.md")
        self.git("commit", "-q", "-m", "seed")
        self.base_head = self.git("rev-parse", "HEAD")

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=self.root,
            check=True,
            text=True,
            capture_output=True,
        )
        return result.stdout.strip()

    def change(self, path: str, before: bytes | None, after: bytes) -> FileChange:
        expected = None if before is None else hashlib.sha256(before).hexdigest()
        return FileChange(path, expected, after)

    def test_apply_retry_and_changed_payload_are_content_bound(self) -> None:
        after = self.before.replace(b"The first rule.", b"The updated rule.")
        change = self.change("wiki/decision.md", self.before, after)

        first = apply_operation(
            self.root,
            operation_id="update-001",
            kind="supersede",
            changes=[change],
            metadata={"reason": "user update"},
        )
        committed_head = self.git("rev-parse", "HEAD")
        retry = apply_operation(
            self.root,
            operation_id="update-001",
            kind="supersede",
            changes=[change],
            metadata={"reason": "user update"},
        )
        changed_retry = apply_operation(
            self.root,
            operation_id="update-001",
            kind="supersede",
            changes=[self.change("wiki/decision.md", self.before, b"different\n")],
            metadata={"reason": "user update"},
        )

        self.assertEqual(first["outcome"], "applied")
        self.assertEqual(retry["outcome"], "already_applied")
        self.assertEqual(changed_retry["outcome"], "conflict")
        self.assertEqual(self.page.read_bytes(), after)
        self.assertEqual(self.git("rev-parse", "HEAD"), committed_head)
        self.assertNotEqual(committed_head, self.base_head)

        manifest = json.loads(
            (self.root / "raw/memory-operations/update-001/manifest.json").read_text()
        )
        self.assertEqual(manifest["changes"][0]["before_sha256"], hashlib.sha256(self.before).hexdigest())
        self.assertEqual(manifest["changes"][0]["after_sha256"], hashlib.sha256(after).hexdigest())
        self.assertNotIn("The first rule.", json.dumps(manifest))

    def test_apply_commit_preserves_unrelated_staged_path(self) -> None:
        unrelated = self.root / "wiki" / "unrelated.md"
        unrelated.write_bytes(b"staged independently\n")
        self.git("add", "wiki/unrelated.md")
        after = self.before.replace(b"The first rule.", b"Committed update.")

        result = apply_operation(
            self.root,
            operation_id="update-staged",
            kind="revise",
            changes=[self.change("wiki/decision.md", self.before, after)],
            metadata={"reason": "staged-path test"},
        )

        committed_paths = set(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines())
        staged = self.git("diff", "--cached", "--name-only").splitlines()
        self.assertEqual(result["outcome"], "applied")
        self.assertIn("wiki/decision.md", committed_paths)
        self.assertNotIn("wiki/unrelated.md", committed_paths)
        self.assertEqual(staged, ["wiki/unrelated.md"])

    def test_preflight_rejects_noncanonical_symlink_and_sensitive_changes(self) -> None:
        outside = Path(self.temp.name) / "outside.md"
        outside.write_bytes(b"outside\n")
        (self.root / "wiki" / "linked.md").symlink_to(outside)
        with self.assertRaises(ValueError):
            apply_operation(
                self.root,
                operation_id="bad-path",
                kind="revise",
                changes=[FileChange("wiki/../wiki/decision.md", hashlib.sha256(self.before).hexdigest(), b"x")],
                metadata={},
            )
        with self.assertRaises(ValueError):
            apply_operation(
                self.root,
                operation_id="bad-link",
                kind="revise",
                changes=[FileChange("wiki/linked.md", None, b"linked\n")],
                metadata={},
            )
        with self.assertRaises(ValueError):
            apply_operation(
                self.root,
                operation_id="secret-payload",
                kind="revise",
                changes=[self.change("wiki/decision.md", self.before, b"api_key: sk-AAAAAAAAAAAAAAAAAAAAAAAA\n")],
                metadata={},
            )
        self.assertEqual(self.page.read_bytes(), self.before)

    def test_preflight_rejects_sensitive_operation_kind_before_history_or_commit(self) -> None:
        with self.assertRaisesRegex(ValueError, "kind contains sensitive material"):
            apply_operation(
                self.root,
                operation_id="secret-kind",
                kind="sk-abcdefghijklmnopqrst",
                changes=[self.change("wiki/decision.md", self.before, b"Safe changed content.\n")],
                metadata={"reason": "kind validation"},
            )

        self.assertEqual(self.page.read_bytes(), self.before)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base_head)
        self.assertFalse((self.root / "raw/memory-operations/secret-kind").exists())

    def test_preflight_rejects_protected_page_without_explicit_authorization(self) -> None:
        protected = self.root / "wiki" / "people" / "person.md"
        protected.parent.mkdir(parents=True)
        before = b"---\ntitle: Person\ntype: person\n---\nPrivate memory.\n"
        protected.write_bytes(before)
        self.git("add", "wiki/people/person.md")
        self.git("commit", "-q", "-m", "protected fixture")

        with self.assertRaises(ValueError):
            apply_operation(
                self.root,
                operation_id="protected-update",
                kind="revise",
                changes=[self.change("wiki/people/person.md", before, before + b"New detail.\n")],
                metadata={"reason": "should be rejected"},
            )

        self.assertEqual(protected.read_bytes(), before)

    def test_write_failure_restores_every_canonical_file(self) -> None:
        second = self.root / "wiki" / "second.md"
        second_before = b"---\ntitle: Second\ntype: concept\n---\nOld.\n"
        second.write_bytes(second_before)
        self.git("add", "wiki/second.md")
        self.git("commit", "-q", "-m", "second fixture")
        baseline_head = self.git("rev-parse", "HEAD")
        second_after = second_before.replace(b"Old.", b"New.")
        original_replace = os.replace
        failed = False

        def fail_once(source: object, destination: object) -> None:
            nonlocal failed
            if Path(destination) == second and not failed:
                failed = True
                raise OSError("simulated replace failure")
            original_replace(source, destination)

        with patch("second_brain_mcp.memory_operations.os.replace", side_effect=fail_once):
            result = apply_operation(
                self.root,
                operation_id="write-failure",
                kind="revise",
                changes=[
                    self.change("wiki/decision.md", self.before, b"Changed.\n"),
                    self.change("wiki/second.md", second_before, second_after),
                ],
                metadata={"reason": "fault injection"},
            )

        self.assertEqual(result["outcome"], "conflict")
        self.assertEqual(self.page.read_bytes(), self.before)
        self.assertEqual(second.read_bytes(), second_before)
        self.assertEqual(self.git("rev-parse", "HEAD"), baseline_head)

    def test_recovery_rolls_back_partial_precommit_replacements_idempotently(self) -> None:
        second = self.root / "wiki" / "second.md"
        second_before = b"---\ntitle: Second\ntype: concept\n---\nOld.\n"
        second.write_bytes(second_before)
        self.git("add", "wiki/second.md")
        self.git("commit", "-q", "-m", "second fixture")
        base = self.git("rev-parse", "HEAD")

        def crash_after_first_replace(point: str) -> None:
            if point == "after_replace:wiki/decision.md":
                raise SimulatedCrash()

        with patch("second_brain_mcp.memory_operations._fault_point", side_effect=crash_after_first_replace):
            with self.assertRaises(SimulatedCrash):
                apply_operation(
                    self.root,
                    operation_id="crash-before-commit",
                    kind="revise",
                    changes=[
                        self.change("wiki/decision.md", self.before, b"Changed.\n"),
                        self.change("wiki/second.md", second_before, b"Changed too.\n"),
                    ],
                    metadata={"reason": "recovery test"},
                )

        recover_operations(self.root)
        recover_operations(self.root)
        self.assertEqual(self.page.read_bytes(), self.before)
        self.assertEqual(second.read_bytes(), second_before)
        self.assertEqual(self.git("rev-parse", "HEAD"), base)

    def test_recovery_cleans_prepared_only_operation_without_advancing_generation(self) -> None:
        generation_file = self.root / ".second-brain-cache" / "wiki-source-generation"
        generation_file.parent.mkdir(parents=True, exist_ok=True)
        generation_file.write_text("4\n", encoding="ascii")

        def crash_after_prepare(point: str) -> None:
            if point == "after_prepared":
                raise SimulatedCrash()

        with patch("second_brain_mcp.memory_operations._fault_point", side_effect=crash_after_prepare):
            with self.assertRaises(SimulatedCrash):
                apply_operation(
                    self.root,
                    operation_id="prepared-only",
                    kind="revise",
                    changes=[self.change("wiki/decision.md", self.before, b"Prepared update.\n")],
                    metadata={"reason": "prepared recovery"},
                )

        recovered = recover_operations(self.root)
        self.assertEqual(recovered[0]["conflicts"][0]["reason"], "prepared_operation_rolled_back")
        self.assertEqual(self.page.read_bytes(), self.before)
        self.assertEqual(generation_file.read_text(encoding="ascii"), "4\n")
        self.assertFalse((self.root / "raw/memory-operations/prepared-only").exists())

    def test_recovery_finds_committed_operation_before_cache_bookkeeping(self) -> None:
        after = self.before.replace(b"The first rule.", b"Committed before crash.")

        def crash_after_ref_update(point: str) -> None:
            if point == "after_ref_update":
                raise SimulatedCrash()

        with patch("second_brain_mcp.memory_operations._fault_point", side_effect=crash_after_ref_update):
            with self.assertRaises(SimulatedCrash):
                apply_operation(
                    self.root,
                    operation_id="crash-after-commit",
                    kind="revise",
                    changes=[self.change("wiki/decision.md", self.before, after)],
                    metadata={"reason": "commit lookup"},
                )

        committed_head = self.git("rev-parse", "HEAD")
        recovered = recover_operations(self.root)
        repeated = recover_operations(self.root)
        self.assertEqual(self.page.read_bytes(), after)
        self.assertEqual(self.git("rev-parse", "HEAD"), committed_head)
        self.assertEqual(recovered[0]["outcome"], "already_applied")
        self.assertEqual(repeated, [])

    def test_cas_failure_preserves_external_commit_and_rolls_back_own_postimage(self) -> None:
        after = self.before.replace(b"The first rule.", b"Uncommitted own update.")
        external_head: list[str] = []

        def race_external_commit(point: str) -> None:
            if point == "before_ref_update":
                external = self.root / "wiki" / "external.md"
                external.write_bytes(b"external commit survives\n")
                self.git("add", "wiki/external.md")
                self.git("commit", "-q", "-m", "external writer")
                external_head.append(self.git("rev-parse", "HEAD"))

        with patch("second_brain_mcp.memory_operations._fault_point", side_effect=race_external_commit):
            result = apply_operation(
                self.root,
                operation_id="cas-conflict",
                kind="revise",
                changes=[self.change("wiki/decision.md", self.before, after)],
                metadata={"reason": "race test"},
            )

        self.assertEqual(result["outcome"], "conflict")
        self.assertEqual(self.git("rev-parse", "HEAD"), external_head[0])
        self.assertEqual((self.root / "wiki/external.md").read_bytes(), b"external commit survives\n")
        self.assertEqual(self.page.read_bytes(), self.before)

    def test_undo_conflicts_with_later_edit_and_archives_created_pages(self) -> None:
        after = self.before.replace(b"The first rule.", b"Replacement rule.")
        apply_operation(
            self.root,
            operation_id="update-for-undo",
            kind="supersede",
            changes=[self.change("wiki/decision.md", self.before, after)],
            metadata={"reason": "undo fixture"},
        )
        self.page.write_bytes(b"later user edit\n")
        conflict = undo_operation(
            self.root,
            operation_id="update-for-undo",
            undo_id="undo-conflict",
            reason="do not overwrite later edit",
        )
        self.assertEqual(conflict["outcome"], "conflict")
        self.assertEqual(self.page.read_bytes(), b"later user edit\n")

        created = (
            b"---\ntitle: Replacement\ntype: concept\nstatus: active\n---\n"
            b"New canonical page.\n"
        )
        apply_operation(
            self.root,
            operation_id="create-for-undo",
            kind="create",
            changes=[self.change("wiki/replacement.md", None, created)],
            metadata={"reason": "new page"},
        )
        archived = undo_operation(
            self.root,
            operation_id="create-for-undo",
            undo_id="undo-created",
            reason="archive replacement",
        )
        repeated_archive = undo_operation(
            self.root,
            operation_id="create-for-undo",
            undo_id="undo-created",
            reason="archive replacement",
        )
        replacement = (self.root / "wiki/replacement.md").read_text(encoding="utf-8")
        self.assertEqual(archived["outcome"], "applied")
        self.assertEqual(repeated_archive["outcome"], "already_applied")
        self.assertIn("status: archived", replacement)
        self.assertIn("undo_of: create-for-undo", replacement)
        self.assertIn("New canonical page.", replacement)

    def test_backup_restore_and_index_rebuild_preserve_undone_canonical_state(self) -> None:
        from scripts.backup_second_brain import create_backup, restore_backup

        revised = self.before.replace(b"The first rule.", b"The revised rule.")
        apply_operation(
            self.root,
            operation_id="backup-update",
            kind="supersede",
            changes=[self.change("wiki/decision.md", self.before, revised)],
            metadata={"reason": "backup fixture"},
        )
        undone = undo_operation(
            self.root,
            operation_id="backup-update",
            undo_id="backup-undo",
            reason="restore original decision",
        )
        self.assertEqual(undone["outcome"], "applied")

        archive = create_backup(self.root, Path(self.temp.name) / "backups", service_unit=None)
        restored = Path(self.temp.name) / "restored"
        restore_backup(archive, restored)
        (restored / ".second-brain-cache" / "retrieval.sqlite3").unlink(missing_ok=True)
        reader = Vault(restored)
        reader.rebuild_retrieval_index()

        self.assertEqual((restored / "wiki/decision.md").read_bytes(), self.before)
        self.assertEqual([item["path"] for item in reader.search_wiki("first rule")], ["wiki/decision.md"])
        self.assertTrue((restored / "raw/memory-operations/backup-update/manifest.json").is_file())
        self.assertTrue((restored / "raw/memory-operations/backup-undo/manifest.json").is_file())


if __name__ == "__main__":
    unittest.main()
