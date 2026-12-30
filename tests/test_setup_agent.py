"""Isolated checks for the multi-client setup and stdio transport."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from scripts import setup_agent as agent
from second_brain_mcp.vault import Vault


class AgentSetupTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.home = Path(self.work.name)
        self.vault = self.home / "sample space" / "vault"
        # Direct Git and Vault calls must stay separate from both the host and
        # the deliberately conflicting settings passed to the CLI below.
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "SECOND_BRAIN_"))}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), XDG_CONFIG_HOME=str(self.home))
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.env = {
            "HOME": str(self.home), "USERPROFILE": str(self.home), "PATH": os.environ["PATH"],
            "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
            "SECOND_BRAIN_ROOT": str(self.home / "unrelated"),
            "SECOND_BRAIN_MCP_ENABLE_WRITE": "1",
            "SECOND_BRAIN_MCP_ENABLE_OPENAI": "1",
            "GIT_DIR": str(self.home / "unrelated.git"),
        }

    def cli(self, *args, success=True):
        result = subprocess.run(
            [sys.executable, "-I", str(agent.SCRIPT), *args],
            cwd=self.home, capture_output=True, text=True, env=self.env, timeout=60,
        )
        self.assertEqual(result.returncode == 0, success, result.stderr)
        self.assertFalse((self.home / "unrelated").exists())
        self.assertFalse((self.home / "unrelated.git").exists())
        return result

    def test_demo_uses_synthetic_data_and_leaves_no_profile(self):
        result = self.cli("demo")
        self.assertIn("by touch after dark", result.stdout)
        self.assertIn("Source: wiki/decisions/", result.stdout)
        self.assertIn("local wiki reader verified the same citation", result.stdout)
        self.assertIn("Temporary vault removed", result.stdout)
        self.assertFalse((self.home / ".local").exists())
        self.assertFalse((self.home / ".codex").exists())

    def test_missing_git_then_retry_and_recall_read_only(self):
        root = self.home / "Moon garden 月"
        args = ("setup", "--vault", str(root))
        with patch.dict(self.env, PATH=str(self.home)):
            failed = self.cli(*args, success=False)
        self.assertIn("git", failed.stderr.lower())
        self.assertFalse(failed.stdout)
        self.assertFalse(root.exists())
        result = self.cli(*args)
        entry = json.loads(result.stdout)["mcpServers"][agent.NAME]
        self.assertEqual(root.stat().st_mode & 0o777, 0o700)
        self.assertEqual(subprocess.check_output(["git", "status", "--porcelain"], cwd=root), b"")
        self.assertEqual(subprocess.check_output(["git", "remote"], cwd=root), b"")

        saved = Vault(root, write_enabled=True).save_memory(
            title=agent.TITLE, content=agent.DECISION, page_type="decision",
        )
        cmd = [entry["command"], *entry["args"]]
        digest = asyncio.run(agent.probe(cmd, write=False, sample=saved["path"]))
        self.assertEqual(digest, hashlib.sha256((root / saved["path"]).read_bytes()).hexdigest())

    def test_generated_config_starts_a_read_only_server_from_another_directory(self):
        result = self.cli("setup", "--vault", str(self.vault), "--client", "cursor")
        entry = json.loads(result.stdout)["mcpServers"][agent.NAME]
        self.assertEqual([entry["command"], *entry["args"]], agent.command(self.vault))
        self.assertNotIn("--write", entry["args"])
        self.assertNotIn("token", result.stdout.lower())
        self.assertTrue((self.vault / "wiki/index.md").is_file())
        self.assertFalse((self.home / ".cursor").exists())

    def test_one_client_can_write_and_another_can_read_the_same_page(self):
        args = ["setup", "--vault", str(self.vault)]
        writer = self.cli(*args, "--client", "codex", "--write")
        reader = self.cli(*args, "--client", "vscode")
        a = tomllib.loads(writer.stdout)["mcp_servers"][agent.NAME]
        b = json.loads(reader.stdout)["servers"][agent.NAME]
        self.assertEqual(b["type"], "stdio")

        async def exercise():
            def session(entry):
                params = StdioServerParameters(command=entry["command"], args=entry["args"], cwd=self.home)
                return Client(params, mode="legacy", read_timeout_seconds=20)

            async with session(a) as client:
                note = await client.call_tool("save_memory", {
                    "title": agent.TITLE, "page_type": "decision", "content": agent.DECISION,
                })
                self.assertTrue(note.structured_content["commit"]["committed"])
                path = note.structured_content["path"]
            async with session(b) as client:
                self.assertNotIn("save_memory", {t.name for t in (await client.list_tools()).tools})
                page = await client.call_tool("read_page", {"path": path})
                self.assertIn(agent.DECISION, page.structured_content["content"])

        asyncio.run(exercise())

    def test_refuses_unrelated_directories_and_an_application_path(self):
        marker = self.home / "keep"
        marker.write_text("untouched")
        for path in (self.home, agent.APP / "wiki"):
            self.cli("setup", "--vault", str(path), success=False)
        self.assertEqual(marker.read_text(), "untouched")
        self.assertFalse((self.home / ".git").exists())

    def test_does_not_implicitly_attach_existing_default_vault(self):
        target = self.home / ".local/share/second-brain"
        agent.initialize(target)
        result = self.cli("setup", success=False)
        self.assertIn("--vault", result.stderr)
        self.assertFalse(result.stdout)

    def test_setup_refuses_a_partial_vault_from_an_earlier_install(self):
        # A failed initial commit used to leave all the expected paths in place.
        wiki = self.vault / "wiki"
        wiki.mkdir(parents=True)
        for name in ("index.md", "log.md"):
            (wiki / name).write_text("keep")
        subprocess.run(["git", "init", "-q"], cwd=self.vault, check=True)
        result = self.cli("setup", "--vault", str(self.vault), success=False)
        self.assertFalse(result.stdout)
        self.assertIn("commit", result.stderr)
        self.assertIn("--vault", result.stderr)
        self.assertEqual((wiki / "index.md").read_text(), "keep")

    def test_all_client_shapes_keep_command_and_arguments_separate(self):
        cmd = agent.command(self.vault, write=True)
        for client in agent.CLIENTS:
            with self.subTest(client=client):
                text = agent.config(client, cmd)
                if client == "opencode":
                    entry = json.loads(text)["mcp"]["servers"][agent.NAME]
                    self.assertEqual(entry, {"type": "local", "command": cmd})
                    continue
                if client == "codex":
                    entry = tomllib.loads(text)["mcp_servers"][agent.NAME]
                else:
                    key = "servers" if client == "vscode" else "mcpServers"
                    entry = json.loads(text)[key][agent.NAME]
                self.assertEqual([entry["command"], *entry["args"]], cmd)
                self.assertTrue(Path(entry["command"]).is_absolute())

    def test_native_registration_is_explicit_and_refuses_collisions(self):
        cmd = agent.command(self.vault)
        with patch.dict(os.environ, self.env, clear=True), \
             patch.object(agent.shutil, "which", side_effect=lambda binary: binary), \
             patch.object(agent.subprocess, "run") as execute:
            execute.return_value = subprocess.CompletedProcess([], 0)
            with self.assertRaises(ValueError):
                agent.install_command("codex", cmd)
            execute.return_value = subprocess.CompletedProcess(
                [], 1, stderr=b"Error: No MCP server named 'second-brain' found."
            )
            self.assertEqual(agent.install_command("codex", cmd), ["codex", "mcp", "add", agent.NAME, "--", *cmd])
            for name, path in [("claude-code", ".claude.json"), ("gemini", ".gemini/settings.json")]:
                add = agent.install_command(name, cmd)
                self.assertIn("user", add)
                self.assertEqual(add[-len(cmd[1:]):], cmd[1:])
                f = self.home / path
                f.parent.mkdir(exist_ok=True)
                text = json.dumps({"mcpServers": {agent.NAME: {"command": "keep"}}})
                f.write_text(text)
                with self.assertRaises(ValueError):
                    agent.install_command(name, cmd)
                self.assertEqual(f.read_text(), text)

    def test_config_only_client_cannot_silently_install(self):
        self.cli("setup", "--client", "vscode", "--install", success=False)
        self.assertFalse((self.home / ".local").exists())
