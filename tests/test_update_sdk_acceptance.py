from __future__ import annotations

import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path

from second_brain_mcp.native_server import NativeServerSettings, create_app
from second_brain_mcp.server import Vault
from tests.native_mcp_test_support import mcp_client, run_uvicorn


LOCAL_TOKEN = "t" * 32


class UpdateSDKAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    def make_app(
        self,
        root: Path,
        vault: Vault,
        *,
        write_enabled: bool,
        openai_enabled: bool = False,
    ):
        settings = NativeServerSettings.from_env(
            {
                "SECOND_BRAIN_MCP_HTTP_TOKEN": LOCAL_TOKEN,
                "SECOND_BRAIN_ROOT": str(root),
                "SECOND_BRAIN_MCP_ENABLE_WRITE": "true" if write_enabled else "false",
                "SECOND_BRAIN_MCP_ENABLE_OPENAI": "true" if openai_enabled else "false",
            }
        )
        return create_app(settings, vault=vault)

    async def test_disposable_sdk_update_briefing_undo_and_rebuild_journey(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name) / "vault"
        project = root / "wiki" / "projects" / "atlas.md"
        previous = root / "wiki" / "decisions" / "routing.md"
        project.parent.mkdir(parents=True)
        previous.parent.mkdir(parents=True)
        project.write_text(
            "---\n"
            "title: Atlas Project\n"
            "type: project\n"
            "status: active\n"
            "privacy: personal\n"
            "trust_zone: canonical\n"
            "scope: atlas\n"
            "---\n\n"
            "# Atlas Project\n\nRouting decision: [[Routing]].\n",
            encoding="utf-8",
        )
        previous_bytes = (
            "---\n"
            "title: Routing\n"
            "type: decision\n"
            "status: active\n"
            "privacy: personal\n"
            "confidence: high\n"
            "trust_zone: canonical\n"
            "scope: atlas\n"
            "valid_from: 2026-01-01\n"
            "---\n\n"
            "# Routing\n\n"
            "## Structured Claims\n"
            "```json\n"
            '[{"subject":"Atlas routing","relation":"uses","value":"amber",'
            '"scope":"atlas","valid_from":"2026-01-01"}]\n'
            "```\n\n"
            "Atlas routing uses amber.\n"
        ).encode("utf-8")
        previous.write_bytes(previous_bytes)
        for command in (
            ["git", "init", "-q", "--initial-branch=main"],
            ["git", "config", "user.name", "Test User"],
            ["git", "config", "user.email", "test@example.invalid"],
            ["git", "add", "wiki/projects/atlas.md", "wiki/decisions/routing.md"],
            ["git", "commit", "-q", "-m", "seed"],
        ):
            subprocess.run(command, cwd=root, check=True, capture_output=True)

        class LocalProvider:
            def embed_text(self, _text, _model, dimensions):
                return [1.0] + [0.0] * (dimensions - 1)

            def rerank_results(self, _query, candidates, _model):
                return [
                    {"path": item["path"], "score": 1.0}
                    for item in candidates
                ]

        vault = Vault(
            root,
            write_enabled=True,
            openai_enabled=True,
            openai_client=LocalProvider(),
        )
        app = self.make_app(
            root,
            vault,
            write_enabled=True,
            openai_enabled=True,
        )
        old_digest = hashlib.sha256(previous_bytes).hexdigest()
        update_arguments = {
            "operation_id": "sdk-atlas-update-1",
            "previous_paths": ["wiki/decisions/routing.md"],
            "expected_hashes": {"wiki/decisions/routing.md": old_digest},
            "title": "Current Routing",
            "content": (
                "## Structured Claims\n"
                "```json\n"
                '[{"subject":"Atlas routing","relation":"uses","value":"cobalt",'
                '"scope":"atlas","valid_from":"2026-10-01"}]\n'
                "```\n\n"
                "Atlas routing uses cobalt."
            ),
            "reason": "The Atlas route changed.",
            "scope": "atlas",
            "effective_at": "2026-10-01",
        }

        async with run_uvicorn(app) as running:
            async with mcp_client(f"{running.base_url}/mcp", LOCAL_TOKEN) as client:
                update = await client.call_tool("update_memory", update_arguments)
                self.assertFalse(update.is_error, update.content)
                updated = update.structured_content
                self.assertEqual(updated["outcome"], "applied")
                self.assertEqual(updated["previous_paths"], ["wiki/decisions/routing.md"])
                replacement_path = updated["path"]
                public_update = str(updated)
                self.assertNotIn("memory-operations", public_update)
                self.assertNotIn("raw/", public_update)
                self.assertNotIn("intent_sha256", public_update)

                changed_retry = {
                    **update_arguments,
                    "content": "The Atlas route changed to violet.",
                }
                retry = await client.call_tool("update_memory", changed_retry)
                self.assertFalse(retry.is_error, retry.content)
                self.assertEqual(retry.structured_content["outcome"], "conflict")
                self.assertNotIn("path", retry.structured_content)
                self.assertNotIn("previous_paths", retry.structured_content)
                self.assertNotIn("memory-operations", str(retry.structured_content))

                fast = await client.call_tool(
                    "recall_context",
                    {
                        "query": "Atlas routing uses cobalt",
                        "page_types": ["decision"],
                        "include_recent": False,
                        "scope": "atlas",
                        "as_of": "2026-10-15",
                        "mode": "fast",
                    },
                )
                balanced = await client.call_tool(
                    "recall_context",
                    {
                        "query": "Atlas routing uses cobalt",
                        "page_types": ["decision"],
                        "include_recent": False,
                        "scope": "atlas",
                        "as_of": "2026-10-15",
                        "mode": "balanced",
                    },
                )
                for result in (fast, balanced):
                    self.assertFalse(result.is_error, result.content)
                    paths = {
                        item["path"]
                        for item in result.structured_content["recommended_context"]
                    }
                    self.assertIn(replacement_path, paths)
                    self.assertNotIn("wiki/decisions/routing.md", paths)

                briefing = await client.call_tool(
                    "project_briefing",
                    {
                        "project": "atlas",
                        "since": "2026-09-15",
                        "as_of": "2026-10-15",
                    },
                )
                self.assertFalse(briefing.is_error, briefing.content)
                self.assertEqual(briefing.structured_content["project"], "wiki/projects/atlas.md")
                event_kinds = {item["kind"] for item in briefing.structured_content["changes"]}
                self.assertIn("claim_started", event_kinds)
                self.assertIn("claim_ended", event_kinds)
                public_briefing = str(briefing.structured_content)
                self.assertNotIn("memory-operations", public_briefing)
                self.assertNotIn("raw/", public_briefing)

                undo = await client.call_tool(
                    "undo_memory_operation",
                    {
                        "operation_id": "sdk-atlas-update-1",
                        "undo_id": "sdk-atlas-undo-1",
                        "reason": "The update fixture is being reversed.",
                    },
                )
                self.assertFalse(undo.is_error, undo.content)
                self.assertEqual(undo.structured_content["outcome"], "applied")
                self.assertEqual(previous.read_bytes(), previous_bytes)
                public_undo = str(undo.structured_content)
                self.assertNotIn("memory-operations", public_undo)
                self.assertNotIn("raw/", public_undo)

                for operation_id in ("sdk-atlas-update-1", "sdk-atlas-undo-1"):
                    history = await client.call_tool(
                        "read_page",
                        {
                            "path": (
                                f"raw/memory-operations/{operation_id}/manifest.json"
                            )
                        },
                    )
                    self.assertTrue(history.is_error)
                    self.assertIsNone(history.structured_content)
                    self.assertNotIn("raw/memory-operations", history.content[0].text)
                    self.assertNotIn("manifest_sha256", history.content[0].text)

                visible = await client.call_tool(
                    "search_wiki", {"query": "Atlas routing amber"}
                )
                self.assertFalse(visible.is_error, visible.content)
                visible_paths = {
                    item["path"] for item in visible.structured_content["items"]
                }
                self.assertIn("wiki/decisions/routing.md", visible_paths)

                rerecall = await client.call_tool(
                    "recall_context",
                    {
                        "query": "Atlas routing uses amber",
                        "page_types": ["decision"],
                        "scope": "atlas",
                        "as_of": "2026-10-15",
                        "mode": "fast",
                    },
                )
                self.assertFalse(rerecall.is_error, rerecall.content)
                rerecalled_paths = {
                    item["path"]
                    for item in (
                        rerecall.structured_content["recommended_context"]
                        + rerecall.structured_content["recent_context"]
                    )
                }
                self.assertIn(
                    "wiki/decisions/routing.md",
                    rerecalled_paths,
                    rerecall.structured_content,
                )
                self.assertNotIn(replacement_path, rerecalled_paths)

                database = vault._retrieval_db_path()
                if database.exists():
                    database.unlink()
                for mode in ("fast", "balanced"):
                    rebuilt_read = await client.call_tool(
                        "recall_context",
                        {
                            "query": "Atlas routing uses amber",
                            "page_types": ["decision"],
                            "include_recent": False,
                            "scope": "atlas",
                            "as_of": "2026-10-15",
                            "mode": mode,
                        },
                    )
                    self.assertFalse(rebuilt_read.is_error, rebuilt_read.content)
                    paths = {
                        item["path"]
                        for item in rebuilt_read.structured_content["recommended_context"]
                    }
                    self.assertIn("wiki/decisions/routing.md", paths)
                    self.assertNotIn(replacement_path, paths)
                rebuilt_briefing = await client.call_tool(
                    "project_briefing",
                    {
                        "project": "atlas",
                        "since": "2026-09-15",
                        "as_of": "2026-10-15",
                    },
                )
                self.assertFalse(rebuilt_briefing.is_error, rebuilt_briefing.content)
                self.assertEqual(rebuilt_briefing.structured_content["project"], "wiki/projects/atlas.md")


if __name__ == "__main__":
    unittest.main()
