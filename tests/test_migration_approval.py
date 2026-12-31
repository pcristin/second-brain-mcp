"""A reviewed plan must still describe the vault at the start of the first batch."""

from contextlib import chdir, contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from triage_test_support import GitVaultTestCase

from scripts import migrate_storage_structure as migration
from second_brain_mcp.memory_operation_journal import pending_records, read_manifest
from second_brain_mcp.memory_operations import FileChange, recover_operations
from second_brain_mcp.vault_updates import canonical_transaction_lock


SCRIPT = Path(migration.__file__).resolve()
NOTE = "wiki/decisions/seeds.md"
TEXT = "---\ntitle: Orchard trial\ntype: decision\nprivacy: personal\n---\nPrivateBodyCanary.\n"
SETTINGS = {"projects": {"Orchard": ["Garden"], "Pond": []}}


def snapshot(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in root.rglob("*")}


class MigrationApprovalTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.note = self.write(NOTE, TEXT)
        self.other = self.write("wiki/elsewhere.md", "IndependentBodyCanary.\n")
        self.git("add", "wiki")
        self.git("commit", "-qm", "seed decisions")

    def preview(self, config=SETTINGS, **extra):
        return migration.migrate(self.root, config=config, **extra)

    def cli(self, *args, success=True):
        result = subprocess.run([sys.executable, "-I", "-B", SCRIPT, "--root", self.root, *args],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode == 0, success)
        self.assertEqual(result.stderr, "")
        for canary in ("BodyCanary", "SecretCanary", str(self.root)):
            self.assertNotIn(canary, result.stdout)
        return json.loads(result.stdout)

    def test_review_id_stable_across_processes_and_normalized_settings(self):
        cfg = self.write("options.json", json.dumps(SETTINGS))
        before = snapshot(self.root)
        original = self.cli("--config", cfg)
        self.assertRegex(original["preview_id"], r"^[a-f0-9]{64}$")
        self.assertFalse(original["applied"])
        self.assertEqual(original["operations"], [])
        self.assertEqual(original, self.preview())
        self.assertEqual(original, self.preview({"projects": {"Pond": [], "Orchard": ["Garden", "Orchard", "Garden"]}}))
        self.assertEqual(original, self.cli("--config", cfg))
        self.assertEqual(before, snapshot(self.root))
        # Even a mapping with no matching notes is part of the owner's approval.
        edited = self.preview({"projects": {"Orchard": ["Garden"], "Lake": []}})
        self.assertEqual(edited["plan"], original["plan"])
        self.assertNotEqual(edited["preview_id"], original["preview_id"])

    def test_stale_approval_never_writes_including_lock_history_or_git_files(self):
        approved = self.preview()["preview_id"]
        for file, change in ((self.note, TEXT + "edited\n"),
                             (self.other, "IndependentBodyCanary.\r\n"),
                             (self.root / "wiki/new.md", "Extra page\n")):
            original = file.read_bytes() if file.exists() else None
            file.write_bytes(change.encode())
            before = snapshot(self.root)
            with patch.object(migration, "apply_operation") as apply, \
                    patch.object(migration, "canonical_transaction_lock") as lock:
                with self.assertRaisesRegex(ValueError, "stale_preview"):
                    self.preview(apply=True, preview_id=approved)
                apply.assert_not_called()
                lock.assert_not_called()
            self.assertEqual(before, snapshot(self.root))
            if original is None:
                file.unlink()
            else:
                file.write_bytes(original)
        self.other.unlink()
        with self.assertRaisesRegex(ValueError, "stale_preview"):
            self.preview(apply=True, preview_id=approved)

    def test_stale_mapping_and_missing_or_invalid_approval_fail_closed_in_cli(self):
        cfg = self.write("settings.json", json.dumps(SETTINGS))
        approved = self.cli("--config", cfg)["preview_id"]
        cfg.write_text('{"projects":{"Orchard":["Garden"],"Pool":[]}}')
        before = snapshot(self.root)
        for flags, error in (
            (["--apply"], "preview_id_required"),
            (["--preview-id", approved], "apply_required"),
            (["--apply", "--preview-id", "SecretCanary"], "invalid_preview_id"),
            (["--apply", "--preview-id", approved], "stale_preview"),
        ):
            self.assertEqual(self.cli("--config", cfg, *flags, success=False)["error"], error)
        self.assertEqual(before, snapshot(self.root))
        cfg.write_text('{"projects":{}, "projects":{"SecretCanary":[]}}')
        self.cli("--config", cfg, success=False)
        cfg.write_text('{"projects": "SecretCanary"')
        self.cli("--config", cfg, success=False)

    def test_identifier_covers_order_creation_expected_hashes_proposed_bytes_and_grouping(self):
        a, b = FileChange("wiki/a.md", None, b"One."), FileChange("wiki/b.md", "a"*64, b"Two.")
        def identify(batches):
            return migration.preview_identifier({}, {}, batches)
        baseline = identify([[a, b]])
        for changes in ([[b, a]], [[a], [b]], [[a, FileChange(b.path, None, b.after)]],
                        [[a, FileChange(b.path, "b"*64, b.after)]],
                        [[a, FileChange(b.path, b.expected_sha256, b"Different.")]]):
            self.assertNotEqual(identify(changes), baseline)

    def test_receipt_reports_exact_approved_changes_without_policy_or_note_bodies(self):
        policy = dict(path="wiki/decisions/policy.md", predecessors=[NOTE], title="New plan",
                      scope="orchard", effective="2025-02-01", body="PolicyBodyCanary.")
        cfg = self.write("settings.json", json.dumps(dict(**SETTINGS, policy=policy)))
        plan = self.cli("--config", cfg)
        policy["body"] = "UpdatedBodyCanary."
        cfg.write_text(json.dumps(dict(**SETTINGS, policy=policy)))
        args = ["--config", cfg, "--apply", "--preview-id"]
        before = snapshot(self.root)
        self.assertEqual(self.cli(*args, plan["preview_id"], success=False)["error"], "stale_preview")
        self.assertEqual(before, snapshot(self.root))
        approved = self.cli("--config", cfg)
        receipt = self.cli(*args, approved["preview_id"])
        self.assertEqual(receipt["preview_id"], approved["preview_id"])
        self.assertTrue(receipt["applied"])
        self.assertEqual(len(receipt["operations"]), approved["batches"])
        for op, batch in zip(receipt["operations"], approved["plan"], strict=True):
            self.assertEqual(op["outcome"], "applied")
            self.assertEqual(op["changed_paths"], [item["path"] for item in batch])
            manifest = read_manifest(self.root, op["operation_id"])
            self.assertEqual(manifest["metadata"]["preview_id"], approved["preview_id"])
            for change in batch:
                self.assertEqual(self.hash(change["path"]), change["after_sha256"])
        self.assertEqual(receipt["operations"][-1]["commit"], self.git("rev-parse", "HEAD"))
        self.assertIn(policy["body"], (self.root / policy["path"]).read_text())
        self.assertEqual(self.cli(*args, approved["preview_id"], success=False)["error"], "stale_preview")
        self.assertEqual(self.cli("--config", cfg)["changed_files"], 0)

    def test_rechecks_all_sources_and_reloads_config_at_writer_admission(self):
        cfg = self.write("settings.json", json.dumps(SETTINGS))
        for file in (self.other, cfg):
            old = file.read_bytes()
            @contextmanager
            def race(root):
                with canonical_transaction_lock(root):
                    file.write_text("{}")
                    yield
            with patch.object(migration, "canonical_transaction_lock", race), \
                    patch.object(migration, "apply_operation") as apply:
                with self.assertRaisesRegex(ValueError, "stale_preview"):
                    migration.migrate(self.root, True, config_path=cfg, preview_id=self.preview()["preview_id"])
                apply.assert_not_called()
            file.write_bytes(old)

    def test_unsafe_or_unreadable_inputs_do_not_shrink_the_plan_silently(self):
        approved = self.preview()["preview_id"]
        external = self.write("outside/SecretCanary.md", "ExternalBodyCanary.")
        target = self.root / "wiki/subtree"
        target.symlink_to(external.parent, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.preview()
        target.unlink()
        target = self.root / "wiki/linked.md"
        target.symlink_to(external)
        with self.assertRaises(ValueError):
            self.preview(apply=True, preview_id=approved)
        target.unlink()
        os.mkfifo(target)
        self.cli("--config", external, success=False)
        self.cli(success=False)
        target.unlink()
        self.other.write_bytes(b"SecretCanary\xff")
        self.cli(success=False)
        self.cli("--SecretCanary", success=False)
        self.assertEqual(self.note.read_text(), TEXT)

    def test_noop_has_an_id_and_no_journal_or_git_side_effects(self):
        before = snapshot(self.root)
        plan = self.preview({})
        self.assertEqual(plan["plan"], [])
        receipt = self.preview({}, apply=True, preview_id=plan["preview_id"])
        self.assertEqual(receipt["operations"], [])
        self.assertEqual(before, snapshot(self.root))

    def test_relative_vault_and_settings_allow_parent_components_but_never_traverse_links(self):
        cfg = self.write("settings.json", json.dumps(SETTINGS))
        work = self.root / "work"
        work.mkdir()
        (work / "alias").symlink_to(work, target_is_directory=True)
        expected = self.preview()
        with chdir(work):
            relative = Path("..") / ".." / self.root.name
            config = Path("..") / cfg.name
            self.assertEqual(migration.migrate(relative, config_path=config), expected)
            with self.assertRaises(ValueError):
                migration.migrate("alias/../..", config_path=config)
            with self.assertRaises(ValueError):
                migration.migrate(relative, config_path=Path("alias/..") / config)
            receipt = migration.migrate(relative, True, config_path=config, preview_id=expected["preview_id"])
        self.assertEqual(receipt["operations"][-1]["commit"], self.git("rev-parse", "HEAD"))

    def test_existing_indexes_keep_crlf_and_all_original_bytes_when_appending_links(self):
        original = b"# Index  \r\n\r\nPinned line.  \r\n"
        index = self.write("wiki/index.md", original)
        catalog = self.write("wiki/notes/migrated-memory-catalog.md",
                             b"---\r\ntitle: Catalog\r\ntype: project\r\n---\r\n" + b"Entry.\r\n" * 1700)
        policy = dict(path="wiki/decisions/new.md", predecessors=[NOTE], title="New plan",
                      scope="orchard", effective="2025-02-01", body="Review each spring.")
        settings = dict(SETTINGS, policy=policy)
        plan = self.preview(settings)
        self.preview(settings, apply=True, preview_id=plan["preview_id"])
        data = index.read_bytes()
        self.assertTrue(data.startswith(original))
        self.assertIn(b"## Storage navigation\r\n", data)
        self.assertIn(b"Current policy]]\r\n", data)
        for page in (index, catalog):
            self.assertNotIn(b"\n", page.read_bytes().replace(b"\r\n", b""))

    def test_crlf_body_remains_byte_exact_and_unrelated_staged_files_survive(self):
        self.note.write_bytes(TEXT.replace("\n", "\r\n").encode())
        self.write("unrelated", "staged")
        self.git("add", "unrelated")
        approved = self.preview()
        self.preview(apply=True, preview_id=approved["preview_id"])
        self.assertTrue(self.note.read_bytes().endswith(b"---\r\nPrivateBodyCanary.\r\n"))
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "unrelated")

    def two_batches(self):
        for i in range(110):
            self.write(f"wiki/notes/{i:03d}.md", TEXT)
        self.git("add", "wiki")
        self.git("commit", "-qm", "two batches")
        return self.preview()

    def test_already_staged_target_in_later_batch_blocks_first_commit(self):
        plan = self.two_batches()
        late = self.root / plan["plan"][-1][0]["path"]
        late.write_text("IndependentBodyCanary.")
        self.git("add", str(late))
        late.write_text(TEXT)
        head = self.git("rev-parse", "HEAD")
        with self.assertRaisesRegex(ValueError, "path_already_staged"):
            self.preview(apply=True, preview_id=plan["preview_id"])
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), late.relative_to(self.root).as_posix())
        self.assertEqual(self.note.read_text(), TEXT)

    def test_later_batch_conflict_keeps_the_committed_prefix_and_external_edit(self):
        plan = self.two_batches()
        late = self.root / plan["plan"][-1][0]["path"]
        original = migration.apply_operation
        def race(*args, **kwargs):
            result = original(*args, **kwargs)
            if result["outcome"] == "applied":
                late.write_text("IndependentBodyCanary.")
            return result
        with patch.object(migration, "apply_operation", race):
            with self.assertRaisesRegex(ValueError, "migration_conflict") as error:
                self.preview(apply=True, preview_id=plan["preview_id"])
        first, failed = error.exception.operations
        self.assertEqual(first["commit"], self.git("rev-parse", "HEAD"))
        self.assertEqual(failed["outcome"], "conflict")
        self.assertEqual(late.read_text(), "IndependentBodyCanary.")
        self.assertFalse(pending_records(self.root))

    def test_interrupted_batch_still_recovers_before_new_approval(self):
        class Crash(BaseException):
            pass
        def interrupt(step):
            if step.startswith("after_replace:"):
                raise Crash
        approved = self.preview()["preview_id"]
        with patch("second_brain_mcp.memory_operations._fault_point", interrupt):
            with self.assertRaises(Crash):
                self.preview(apply=True, preview_id=approved)
        self.assertTrue(pending_records(self.root))
        before = snapshot(self.root)
        with self.assertRaisesRegex(ValueError, "pending_recovery"):
            self.preview()
        self.assertEqual(before, snapshot(self.root))
        self.assertEqual(recover_operations(self.root)[0]["outcome"], "conflict")
        self.assertFalse(pending_records(self.root))
        self.assertEqual(self.preview()["preview_id"], approved)
