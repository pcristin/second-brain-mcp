"""Standard archive verification and recovery in disposable directories."""
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from scripts import backup_second_brain as backup
from scripts.init_vault import initialize


class StandardBackupIntegrityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "source"
        self.output = self.base / "archives"
        self.target = self.base / "restore"
        page = self.root / "wiki/a.md"
        page.parent.mkdir(parents=True)
        page.write_bytes(b"# Orchard\nKeep a copy.\n")
        os.link(page, page.with_name("b.md"))
        self.archive = backup.create_backup(self.root, self.output, service_unit=None)

    def rewrite(self, change):
        result = self.base / "changed.tar.gz"
        with tarfile.open(self.archive) as source, tarfile.open(result, "w:gz") as archive:
            for member in source:
                data = source.extractfile(member).read() if member.isfile() else b""
                for item, content in change(member, data):
                    item.size = len(content)
                    archive.addfile(item, io.BytesIO(content))
        return result

    def test_rejects_changed_missing_duplicate_and_extra_members(self):
        def alter(item, data):
            if item.name != "wiki/a.md":
                return [(item, data)]
            if case == "same_size_corruption":
                return [(item, data.replace(b"copy", b"file"))]
            if case == "wrong_size":
                return [(item, data + b"!")]
            if case == "missing":
                return []
            if case == "duplicate":
                return [(item, data)] * 2
            return [(item, data), (tarfile.TarInfo("wiki/unexpected.md"), b"extra")]

        for case in ("same_size_corruption", "wrong_size", "missing", "duplicate", "extra"):
            with self.subTest(case=case):
                changed = self.rewrite(alter)
                with self.assertRaises(ValueError):
                    backup.verify_backup(changed)
                with self.assertRaises(ValueError):
                    backup.restore_backup(changed, self.target)
                self.assertFalse(self.target.exists())

    def test_hard_links_are_restored_as_independent_files_without_seeking_to_original(self):
        original = tarfile.TarFile.extractfile

        def regular_only(archive, member):
            self.assertTrue(isinstance(member, tarfile.TarInfo) and member.isfile())
            return original(archive, member)

        with patch.object(tarfile.TarFile, "extractfile", regular_only):
            result = backup.restore_backup(self.archive, self.target)
        self.assertEqual(result["restored_files"], 2)
        first, second = (self.target / f"wiki/{name}.md" for name in ("a", "b"))
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertFalse(first.samefile(second))

    def test_manifest_and_hard_link_must_match_the_original(self):
        def alter(item, data):
            if item.name == "manifest.json":
                index = json.loads(data)
                index["files"][-1]["sha256"] = "0" * 64
                data = json.dumps(index).encode()
            return [(item, data)]

        self.target.mkdir()
        original = self.target / "user.md"
        original.write_text("keep")
        with self.assertRaises(ValueError):
            backup.restore_backup(self.rewrite(alter), self.target, force=True)
        self.assertEqual(original.read_text(), "keep")
        backup.restore_backup(self.archive, self.target, force=True)
        self.assertTrue((self.target / "wiki/a.md").is_file())

    def test_failure_while_publishing_keeps_previous_archive(self):
        prior = self.archive.read_bytes()
        with patch.object(backup, "_utc_stamp", return_value="20990101T000000Z"), \
                patch.object(backup, "_add_file", side_effect=OSError("short write")):
            with self.assertRaises(OSError):
                backup.create_backup(self.root, self.output, keep=1, service_unit=None)
        self.assertEqual(list(self.output.iterdir()), [self.archive])
        self.assertEqual(self.archive.read_bytes(), prior)

    def test_invalid_source_cannot_replace_or_prune_the_last_good_archive(self):
        prior = self.archive.read_bytes()
        service = self.base / "fixture.service"
        service.write_text("[Service]\n")
        empty = self.base / "empty"
        empty.mkdir()
        partial = self.base / "partial"
        (partial / "wiki").mkdir(parents=True)
        (partial / "README.md").write_text("Setup instructions")
        (partial / "wiki/index.md").touch()
        (partial / "wiki/alias.md").symlink_to(self.root / "wiki/a.md")
        same_stamp = "20000101T000000Z"
        for source, unit in ((self.base / "missing", None), (empty, None),
                             (empty, service), (partial, service)):
            for stamp in (same_stamp, "20990101T000000Z"):
                with self.subTest(source=source.name, unit=unit, stamp=stamp):
                    output = Path(tempfile.mkdtemp(dir=self.base))
                    original = output / f"second-brain-backup-{same_stamp}.tar.gz"
                    original.write_bytes(prior)
                    with patch.object(backup, "_utc_stamp", return_value=stamp):
                        with self.assertRaises(ValueError):
                            backup.create_backup(source, output, keep=1, service_unit=unit)
                    self.assertEqual(list(output.iterdir()), [original])
                    self.assertEqual(original.read_bytes(), prior)
                    backup.restore_backup(original, output / "restored")
                    self.assertEqual((output / "restored/wiki/a.md").read_bytes(), b"# Orchard\nKeep a copy.\n")

    def test_missing_root_is_not_created_by_nested_backup_directory(self):
        missing = self.base / "missing"
        with self.assertRaises(ValueError):
            backup.create_backup(missing, missing / "backups", keep=1, service_unit=None)
        self.assertFalse(missing.exists())

    def test_invalid_retention_cannot_overwrite_an_archive_in_the_same_second(self):
        with patch.object(backup, "_utc_stamp", return_value="20990101T000000Z"):
            archive = backup.create_backup(self.root, self.output, service_unit=None)
            prior = archive.read_bytes()
            (self.root / "wiki/a.md").write_text("a newer version")
            with self.assertRaises(ValueError):
                backup.create_backup(self.root, self.output, keep=0, service_unit=None)
        self.assertEqual(archive.read_bytes(), prior)

    def test_initialized_vault_still_rotates_and_restores_after_rejection(self):
        root = self.base / "new"
        root.mkdir()
        with self.assertRaises(ValueError):
            backup.create_backup(root, self.output, keep=1, service_unit=None)
        vault = initialize(self.base / "initialized")
        with patch.object(backup, "_utc_stamp", return_value="20990101T000000Z"):
            archive = backup.create_backup(vault, self.output, keep=1, service_unit=None)
        self.assertEqual(list(self.output.iterdir()), [archive])
        backup.restore_backup(archive, self.target)
        self.assertEqual((self.target / "wiki/index.md").read_bytes(), (vault / "wiki/index.md").read_bytes())

    def test_empty_and_service_only_legacy_archives_cannot_verify_or_replace_a_target(self):
        self.target.mkdir()
        original = self.target / "keep.md"
        original.write_text("keep")
        for service in (False, True):
            with self.subTest(service=service):
                archive = self.base / "legacy.tar.gz"
                entries = []
                if service:
                    unit = self.base / "fixture.service"
                    unit.write_bytes(b"[Service]\n")
                    entries.append(("config/second-brain-mcp.service", unit))
                manifest = backup._manifest(self.root, entries, service_unit=unit if service else None)
                with tarfile.open(archive, "w:gz") as tar:
                    backup._add_bytes(tar, "manifest.json", json.dumps(manifest).encode())
                    for name, source in entries:
                        tar.add(source, arcname=name)
                with self.assertRaises(ValueError):
                    backup.verify_backup(archive)
                with self.assertRaises(ValueError):
                    backup.restore_backup(archive, self.target, force=True)
                self.assertEqual(original.read_text(), "keep")

    def test_content_changed_after_manifest_does_not_replace_last_good_archive(self):
        add = backup._add_file

        def changed(tar, source, relative):
            if relative == "wiki/a.md":
                source.write_bytes(b"# Orchard\nKeep a file.\n")
            add(tar, source, relative)

        with patch.object(backup, "_add_file", side_effect=changed), self.assertRaises(ValueError):
            backup.create_backup(self.root, self.output, keep=1, service_unit=None)
        self.assertTrue(backup.verify_backup(self.archive)["ok"])

    def test_failed_final_rename_rolls_back_existing_target(self):
        self.target.mkdir()
        original = self.target / "keep.md"
        original.write_text("unmodified")
        rename = Path.rename

        def fail_publish(source, target):
            if source.parent.name.startswith(".restore-"):
                raise OSError("publication failed")
            return rename(source, target)

        with patch.object(Path, "rename", fail_publish), self.assertRaises(OSError):
            backup.restore_backup(self.archive, self.target, force=True)
        self.assertEqual(original.read_text(), "unmodified")

    def test_force_refuses_a_git_vault_including_uncommitted_and_ignored_files(self):
        initialize(self.target)

        def head():
            return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.target)

        prior = head()
        edited = self.target / "wiki/index.md"
        edited.write_text("uncommitted")
        ignored = self.target / "raw/inbox/draft.md"
        ignored.parent.mkdir()
        ignored.write_text("ignored")
        with self.assertRaises(FileExistsError):
            backup.restore_backup(self.archive, self.target, force=True)
        self.assertEqual(head(), prior)
        self.assertEqual(edited.read_text(), "uncommitted")
        self.assertEqual(ignored.read_text(), "ignored")
        self.assertFalse((self.target / "wiki/a.md").exists())

    def test_force_refuses_worktree_markers_and_dangling_git_links(self):
        for kind in ("worktree", "dangling"):
            with self.subTest(kind=kind):
                target = self.base / kind
                target.mkdir()
                marker = target / ".git"
                if kind == "worktree":
                    marker.write_text("gitdir: ../repo/worktrees/example\n")
                else:
                    marker.symlink_to("missing")
                with self.assertRaises(FileExistsError):
                    backup.restore_backup(self.archive, target, force=True)
                self.assertTrue(marker.is_file() or marker.is_symlink())

    def test_force_leaves_file_and_symlink_destinations_untouched(self):
        self.target.write_bytes(b"original")
        with self.assertRaises(FileExistsError):
            backup.restore_backup(self.archive, self.target, force=True)
        self.assertEqual(self.target.read_bytes(), b"original")
        alias = self.base / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            backup.restore_backup(self.archive, alias, force=True)
        self.assertTrue(alias.is_symlink())
        self.assertTrue((self.root / "wiki/a.md").is_file())

    def test_force_preserves_prior_non_git_directory_and_returns_its_location(self):
        original = self.target / "raw/inbox/draft.md"
        original.parent.mkdir(parents=True)
        original.write_bytes(b"original")
        receipt = backup.restore_backup(self.archive, self.target, force=True)
        self.assertIn("previous_root", receipt)
        previous = Path(receipt["previous_root"])
        self.assertEqual(previous.parent.parent, self.target.parent)
        self.assertEqual(previous.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual((previous / "raw/inbox/draft.md").read_bytes(), b"original")
        self.assertEqual((self.target / "wiki/a.md").read_bytes(), b"# Orchard\nKeep a copy.\n")

    def test_unverified_links_and_truncated_trailer_fail_before_publish(self):
        def alter(item, data):
            if item.islnk():
                item.linkname = "../outside"
            return [(item, data)]

        with self.assertRaises(ValueError):
            backup.restore_backup(self.rewrite(alter), self.target)
        self.archive.write_bytes(self.archive.read_bytes()[:-4])
        with self.assertRaises(EOFError):
            backup.restore_backup(self.archive, self.target)
        self.assertFalse(self.target.exists())

    def test_retrieval_snapshot_includes_committed_wal_data(self):
        import sqlite3
        from contextlib import closing

        database = self.root / ".second-brain-cache/retrieval.sqlite3"
        database.parent.mkdir()
        with closing(sqlite3.connect(database)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE marker(value TEXT)")
            db.execute("INSERT INTO marker VALUES ('committed')")
            db.commit()
            archive = backup.create_backup(self.root, self.output, service_unit=None)
            backup.restore_backup(archive, self.target)
            with closing(sqlite3.connect(self.target / database.relative_to(self.root))) as restored:
                self.assertEqual(restored.execute("SELECT value FROM marker").fetchone(), ("committed",))
