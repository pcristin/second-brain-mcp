"""Exact worktree and Git-index restoration tests."""

from __future__ import annotations

import subprocess

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class FileRollbackTests(VaultTestCase):
    def test_rollback_preserves_distinct_preexisting_index_blob(self):
        from second_brain_mcp.file_rollback import (
            rollback_files,
            snapshot_files,
        )

        _temp_dir, root = self.make_root()
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(
            ["git", "config", "user.name", "Rollback Tests"],
            cwd=root,
            check=True,
        )
        subprocess.run(
            [
                "git",
                "config",
                "user.email",
                "rollback@example.invalid",
            ],
            cwd=root,
            check=True,
        )
        rel = "wiki/log.md"
        target = root / rel
        target.write_text("baseline\n", encoding="utf-8")
        subprocess.run(["git", "add", rel], cwd=root, check=True)
        subprocess.run(
            ["git", "commit", "-q", "-m", "baseline"],
            cwd=root,
            check=True,
        )
        target.write_text("staged-before\n", encoding="utf-8")
        subprocess.run(["git", "add", rel], cwd=root, check=True)
        target.write_text("working-before\n", encoding="utf-8")
        snapshot = snapshot_files(root, [rel])

        target.write_text("mutation\n", encoding="utf-8")
        subprocess.run(["git", "add", rel], cwd=root, check=True)
        rollback_files(root, snapshot)

        self.assertEqual(target.read_text(encoding="utf-8"), "working-before\n")
        staged = subprocess.run(
            ["git", "show", f":{rel}"],
            cwd=root,
            text=True,
            capture_output=True,
            check=True,
        ).stdout
        self.assertEqual(staged, "staged-before\n")


if __name__ == "__main__":
    unittest.main()
