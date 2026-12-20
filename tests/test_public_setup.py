"""Synthetic installation checks. No remote services or credentials are needed."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from scripts.init_vault import APPLICATION, initialize
from second_brain_mcp.native_server import NativeServerSettings
from second_brain_mcp.runtime_config import https_origin, vault_root
from second_brain_mcp.vault import Vault


class LocalSetupTests(unittest.TestCase):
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
