"""Synthetic installation checks. No remote services or credentials are needed."""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.init_vault import APPLICATION, initialize
from second_brain_mcp.native_server import NativeServerSettings
from second_brain_mcp.runtime_config import https_origin, vault_root
from second_brain_mcp.vault import Vault


class LocalSetupTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(TemporaryDirectory())
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "SECOND_BRAIN_"))}
        env.update(HOME=home, USERPROFILE=home, XDG_CONFIG_HOME=home)
        self.enterContext(patch.dict(os.environ, env, clear=True))

    @unittest.skipUnless(os.name == "posix", "POSIX directory sync")
    def test_parent_sync_failure_preserves_the_published_vault(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "vault"
            with patch("os.fsync", side_effect=OSError("disk error")), self.assertRaisesRegex(OSError, "published"):
                initialize(path)
            self.assertEqual(list(Path(temp).iterdir()), [path])
            self.assertEqual(subprocess.check_output(["git", "rev-list", "--count", "HEAD"], cwd=path), b"1\n")
            with self.assertRaises(FileExistsError):
                initialize(path)

    @unittest.skipUnless(os.name == "posix", "POSIX directory permissions")
    def test_creation_needs_only_search_permission_on_ancestors(self):
        with TemporaryDirectory() as temp:
            ancestor = Path(temp) / "shared"
            parent = ancestor / "mine"
            parent.mkdir(parents=True)
            ancestor.chmod(0o100)
            try:
                path = initialize(parent / "vault")
                self.assertTrue((path / ".git/HEAD").is_file())
            finally:
                ancestor.chmod(0o700)

    def test_failed_or_interrupted_git_commit_can_retry_the_same_path(self):
        run = subprocess.run
        for failure in (subprocess.CalledProcessError(1, ["git", "commit"]), KeyboardInterrupt()):
            with self.subTest(failure=type(failure)), TemporaryDirectory() as temp:
                path = Path(temp) / "Moon garden 月"

                def fail_commit(cmd, **kwargs):
                    if cmd[:2] == ["git", "commit"]:
                        self.assertFalse(path.exists())
                        raise failure
                    return run(cmd, **kwargs)

                with patch("subprocess.run", side_effect=fail_commit), self.assertRaises(type(failure)):
                    initialize(path)
                self.assertEqual(list(Path(temp).iterdir()), [])
                self.assertEqual(initialize(path), path.resolve())
                self.assertEqual(subprocess.check_output(["git", "branch", "--show-current"], cwd=path), b"main\n")
                self.assertEqual(subprocess.check_output(["git", "rev-list", "--count", "HEAD"], cwd=path), b"1\n")

    def test_publication_never_replaces_a_concurrent_destination(self):
        run = subprocess.run
        for kind in ("empty", "populated", "symlink", "file"):
            with self.subTest(kind=kind), TemporaryDirectory() as temp:
                path = Path(temp) / "requested"
                target = Path(temp) / "other"

                def create_destination(cmd, **kwargs):
                    result = run(cmd, **kwargs)
                    if cmd[:2] == ["git", "commit"]:
                        if kind == "symlink":
                            path.symlink_to(target)
                        elif kind == "file":
                            path.write_text("keep")
                        else:
                            path.mkdir()
                            if kind == "populated":
                                (path / "my note").write_text("keep")
                    return result

                with patch("subprocess.run", side_effect=create_destination), self.assertRaises(FileExistsError):
                    initialize(path)
                self.assertEqual(list(Path(temp).iterdir()), [path])
                if kind == "symlink":
                    self.assertEqual(path.readlink(), target)
                elif kind == "file":
                    self.assertEqual(path.read_text(), "keep")
                elif kind == "populated":
                    self.assertEqual((path / "my note").read_text(), "keep")
                else:
                    self.assertEqual(list(path.iterdir()), [])

    def test_expanded_dangling_symlink_is_not_a_new_destination(self):
        with TemporaryDirectory() as temp, patch.dict(os.environ, HOME=temp, USERPROFILE=temp):
            link = Path(temp) / "alias"
            target = Path(temp) / "untouched"
            link.symlink_to(target)
            with self.assertRaises(ValueError):
                initialize(Path("~/alias"))
            self.assertEqual(link.readlink(), target)
            self.assertFalse(target.exists())

    def test_fresh_vault_can_save_commit_reopen_and_recall(self):
        with TemporaryDirectory() as temp:
            root = initialize(Path(temp) / "vault")
            self.assertEqual(root.stat().st_mode & 0o777, 0o700)
            self.assertEqual(Vault(root).lint_vault(), [])
            saved = Vault(root, write_enabled=True).save_memory(
                title="Greenhouse irrigation", content="The orchard uses violet drip valves.",
                page_type="decision",
            )
            reopened = Vault(root)
            self.assertIn("violet drip valves", reopened.read_page(saved["path"]))
            results = reopened.recall_context("Greenhouse irrigation", mode="fast")
            self.assertIn(saved["path"], [row["path"] for row in results["recommended_context"]])
            self.assertEqual(subprocess.check_output(
                ["git", "status", "--porcelain"], cwd=root), b"")
            self.assertEqual(subprocess.check_output(["git", "remote"], cwd=root), b"")

    def test_existing_data_and_application_tree_are_left_alone(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            (path / "existing").write_text("unmodified")
            with self.assertRaises(FileExistsError):
                initialize(path)
            self.assertEqual(list(path.iterdir()), [path / "existing"])
            alias = path / "alias"
            alias.symlink_to(APPLICATION)
            with self.assertRaises(ValueError):
                initialize(alias / "vault")

    def test_loopback_default_and_custom_https_origin(self):
        env = {"SECOND_BRAIN_MCP_HTTP_TOKEN": "x" * 40, "SECOND_BRAIN_MCP_PORT": "8123"}
        local = NativeServerSettings.from_env(env)
        self.assertEqual(local.public_url, "http://127.0.0.1:8123")
        self.assertFalse(local.write_enabled or local.openai_enabled)
        env["SECOND_BRAIN_MCP_PUBLIC_URL"] = "https://notes.example.org:8443/"
        self.assertEqual(NativeServerSettings.from_env(env).public_url, "https://notes.example.org:8443")
        for bad in ("http://notes.example.org", "https://u:p@notes.example.org",
                    "https://*.example.org", "https://notes.example.org/mcp",
                    "https://notes.example.org:0", "https://example.org?x=1",
                    "https://notes.example.org#frag", "https://example.org:99999"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                https_origin(bad)
        with self.assertRaises(ValueError):
            vault_root({"SECOND_BRAIN_ROOT": " "})
