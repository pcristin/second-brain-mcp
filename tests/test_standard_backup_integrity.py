"""Standard archive verification and recovery in disposable directories."""
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from scripts import backup_second_brain as backup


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
