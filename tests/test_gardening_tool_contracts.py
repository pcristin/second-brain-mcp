from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from second_brain_mcp.native_server import NativeServerSettings, create_app
from second_brain_mcp.server import Vault
from tests.native_mcp_test_support import mcp_client, run_uvicorn


LOCAL_TOKEN = "g" * 32


class GardeningToolContractsTests(unittest.IsolatedAsyncioTestCase):
    def make_root(self, *, garden_candidate: bool = False) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name) / "vault"
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / "reviews").mkdir()
        (root / "wiki" / "index.md").write_text("# Wiki\n", encoding="utf-8")
        inbox = "# Review Inbox\n\n"
        if garden_candidate:
            review_id = "a" * 16
            inbox += (
                "## [2026-09-24T00:00:00Z] Resolve an Atlas decision\n\n"
                f"- Review ID: {review_id}\n"
                "- Status: unresolved\n"
                "- Privacy: personal\n"
                "- Context: Confirm a completed Atlas decision.\n\n"
            )
            (root / "wiki" / "decisions" / "resolution.md").write_text(
                "---\ntype: decision\ntitle: Atlas resolution\nscope: atlas\n"
                "status: active\ntrust_zone: canonical\nresolves_reviews:\n"
                f"  - {review_id}\n---\n\nThe Atlas decision is recorded.\n",
                encoding="utf-8",
            )
        (root / "reviews" / "inbox.md").write_text(inbox, encoding="utf-8")
        if garden_candidate:
            for command in (
                ["git", "init", "-q", "--initial-branch=main"],
                ["git", "config", "user.name", "Gardening SDK Test"],
                ["git", "config", "user.email", "gardening-sdk@example.invalid"],
                ["git", "add", "wiki", "reviews"],
                ["git", "commit", "-q", "-m", "seed gardening SDK fixture"],
            ):
                subprocess.run(command, cwd=root, check=True, capture_output=True)
        return root

    def app(self, root: Path, vault: Vault, *, write_enabled: bool):
        settings = NativeServerSettings.from_env(
            {
                "SECOND_BRAIN_MCP_HTTP_TOKEN": LOCAL_TOKEN,
                "SECOND_BRAIN_ROOT": str(root),
                "SECOND_BRAIN_MCP_ENABLE_WRITE": str(write_enabled).lower(),
                "SECOND_BRAIN_MCP_ENABLE_OPENAI": "false",
            }
        )
        return create_app(settings, vault=vault)

    async def test_preview_and_connection_are_readonly_strict_sdk_tools(self) -> None:
        root = self.make_root()
        vault = Vault(root, openai_enabled=False)
        async with run_uvicorn(self.app(root, vault, write_enabled=False)) as running:
            async with mcp_client(f"{running.base_url}/mcp", LOCAL_TOKEN) as client:
                listed = await client.list_tools()
                names = {tool.name for tool in listed.tools}
                tools = {tool.name: tool for tool in listed.tools}
                preview = await client.call_tool("garden_memory", {})
                missing_source = await client.call_tool(
                    "connect_source_to_projects",
                    {"source_path": "raw/sources/missing.md"},
                )

        self.assertTrue({"garden_memory", "connect_source_to_projects"} <= names)
        self.assertNotIn("apply_gardening", names)
        for name in ("garden_memory", "connect_source_to_projects"):
            self.assertTrue(tools[name].annotations.read_only_hint)
            self.assertFalse(tools[name].input_schema["additionalProperties"])
            self.assertFalse(tools[name].output_schema["additionalProperties"])
        self.assertIn("proposal", tools["garden_memory"].description.lower())
        self.assertIn("proposal", tools["connect_source_to_projects"].description.lower())
        self.assertEqual(preview.structured_content["proposals"], [])
        self.assertFalse(preview.is_error, preview.content)
        self.assertEqual(missing_source.structured_content["status"], "source_missing")
        self.assertFalse(missing_source.is_error, missing_source.content)

    async def test_ingest_guidance_connection_apply_and_undo_over_http_sdk(self) -> None:
        root = self.make_root(garden_candidate=True)
        project_path = root / "wiki" / "projects" / "atlas.md"
        project_path.parent.mkdir(parents=True)
        project_path.write_text(
            "---\ntype: project\ntitle: Atlas Migration\nscope: atlas\n"
            "status: active\ntrust_zone: canonical\nprivacy: personal\n---\n\n"
            "Atlas migration workflow uses a staged rollout.\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "wiki/projects/atlas.md"], cwd=root, check=True)
        subprocess.run(
            ["git", "commit", "-q", "-m", "add Atlas project fixture"],
            cwd=root,
            check=True,
        )
        vault = Vault(root, write_enabled=True, openai_enabled=False)
        async with run_uvicorn(self.app(root, vault, write_enabled=True)) as running:
            async with mcp_client(f"{running.base_url}/mcp", LOCAL_TOKEN) as client:
                listed = {tool.name: tool for tool in (await client.list_tools()).tools}
                guidance_shape = listed["ingest_source"].output_schema["properties"][
                    "connection_guidance"
                ]
                self.assertFalse(guidance_shape["additionalProperties"])
                self.assertTrue(listed["apply_gardening"].annotations.destructive_hint)
                ingested = await client.call_tool(
                    "ingest_source",
                    {
                        "title": "Atlas migration source",
                        "content": "The Atlas migration workflow uses a staged rollout.",
                    },
                )
                guidance = ingested.structured_content["connection_guidance"]
                self.assertEqual(guidance["tool"], "connect_source_to_projects")
                sensitive = await client.call_tool(
                    "ingest_source",
                    {
                        "title": "Sensitive source",
                        "content": "An internal note kept out of connection discovery.",
                        "privacy": "sensitive",
                    },
                )
                self.assertFalse(sensitive.is_error, sensitive.content)
                self.assertTrue(
                    sensitive.structured_content["raw_path"].startswith("raw/inbox/")
                )
                self.assertNotIn(
                    "connection_guidance", sensitive.structured_content
                )
                connected = await client.call_tool(
                    guidance["tool"],
                    {
                        "source_path": guidance["source_path"],
                        "project_paths": ["wiki/projects/atlas.md"],
                    },
                )
                self.assertFalse(connected.is_error, connected.content)
                self.assertEqual(connected.structured_content["status"], "ok")
                self.assertTrue(connected.structured_content["connections"][0]["proposal_only"])

                gardened = await client.call_tool("garden_memory", {"limit": 5})
                self.assertFalse(gardened.is_error, gardened.content)
                proposal = gardened.structured_content["proposals"][0]
                forged = {**proposal, "unexpected": "reject"}
                rejected = await client.call_tool(
                    "apply_gardening",
                    {"operation_id": "garden-contract", "proposals": [forged]},
                )
                self.assertTrue(rejected.is_error)
                applied = await client.call_tool(
                    "apply_gardening",
                    {"operation_id": "garden-contract", "proposals": [proposal]},
                )
                self.assertFalse(applied.is_error, applied.content)
                item = applied.structured_content["items"][0]
                self.assertEqual(item["outcome"], "applied")
                self.assertEqual(item["undo_id"], item["operation_id"] + "-undo")
                undone = await client.call_tool(
                    "undo_memory_operation",
                    {
                        "operation_id": item["operation_id"],
                        "undo_id": item["undo_id"],
                        "reason": "Undo the test gardening operation.",
                    },
                )
                self.assertFalse(undone.is_error, undone.content)
                self.assertEqual(undone.structured_content["outcome"], "applied")


if __name__ == "__main__":
    unittest.main()
