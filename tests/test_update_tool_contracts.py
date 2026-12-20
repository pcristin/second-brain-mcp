from __future__ import annotations

import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path

from second_brain_mcp.native_server import NativeServerSettings, create_app
from second_brain_mcp.server import Vault
from second_brain_mcp.tool_registry import build_tool_registry
from tests.native_mcp_test_support import mcp_client, run_uvicorn


LOCAL_TOKEN = "t" * 32


class UpdateToolContractsTests(unittest.IsolatedAsyncioTestCase):
    def make_root(self) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name) / "vault"
        (root / "wiki").mkdir(parents=True)
        (root / "wiki" / "index.md").write_text("# Wiki\n", encoding="utf-8")
        return root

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

    async def test_catalog_and_registry_expose_new_tools_with_write_gate(self) -> None:
        root = self.make_root()
        readonly_vault = Vault(root)
        async with run_uvicorn(
            self.make_app(root, readonly_vault, write_enabled=False)
        ) as running:
            async with mcp_client(f"{running.base_url}/mcp", LOCAL_TOKEN) as client:
                readonly_names = {
                    tool.name for tool in (await client.list_tools()).tools
                }

        self.assertIn("project_briefing", readonly_names)
        self.assertNotIn("update_memory", readonly_names)
        self.assertNotIn("manage_task", readonly_names)
        self.assertNotIn("undo_memory_operation", readonly_names)

        write_vault = Vault(root, write_enabled=True, openai_enabled=False)
        async with run_uvicorn(
            self.make_app(root, write_vault, write_enabled=True)
        ) as running:
            async with mcp_client(f"{running.base_url}/mcp", LOCAL_TOKEN) as client:
                listed = await client.list_tools()
            write_names = {tool.name for tool in listed.tools}
        expected = {
            "project_briefing",
            "manage_task",
            "update_memory",
            "undo_memory_operation",
        }
        self.assertTrue(expected <= write_names)
        self.assertEqual(write_names, set(build_tool_registry(write_vault)))

    def make_git_root(self) -> tuple[Path, Path, bytes]:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name) / "vault"
        page = root / "wiki" / "decisions" / "routing.md"
        page.parent.mkdir(parents=True)
        before = (
            b"---\ntitle: Routing\ntype: decision\nstatus: active\n"
            b"privacy: personal\nconfidence: high\nscope: atlas\n"
            b"valid_from: 2026-01-01\n---\n\n"
            b"# Routing\n\nAtlas routing uses amber.\n"
        )
        page.write_bytes(before)
        for command in (
            ["git", "init", "-q", "--initial-branch=main"],
            ["git", "config", "user.name", "Test User"],
            ["git", "config", "user.email", "test@example.invalid"],
            ["git", "add", "wiki/decisions/routing.md"],
            ["git", "commit", "-q", "-m", "seed"],
        ):
            subprocess.run(command, cwd=root, check=True, capture_output=True)
        return root, page, before

    async def test_sdk_protected_goal_and_independent_task_completion(self) -> None:
        root, _, _ = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        app = self.make_app(root, vault, write_enabled=True)
        async with run_uvicorn(app) as running:
            async with mcp_client(f"{running.base_url}/mcp", LOCAL_TOKEN) as client:
                saved = await client.call_tool("save_memory", {
                    "title": "Review gate", "page_type": "goal", "scope": "atlas",
                    "content": "- [ ] Check the launch plan", "sources": ["https://example.org/atlas"],
                })
                self.assertFalse(saved.is_error, saved.content)
                path = saved.structured_content["path"]
                raw = (root / path).read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root)
                response = await client.call_tool("update_memory", {
                    "operation_id": "protected-sdk-check", "previous_paths": [path],
                    "expected_hashes": {path: digest}, "scope": "atlas",
                    "title": "Revised gate", "content": "New content", "reason": "New plan",
                    "effective_at": "2026-12-17",
                })
                self.assertTrue(response.is_error)
                self.assertIn("protected_predecessor", response.content[0].text)
                self.assertNotIn(path, response.content[0].text)
                self.assertEqual(head, subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root))
                self.assertEqual(raw, (root / path).read_bytes())
                active = await client.call_tool("list_commitments", {"scope": "atlas"})
                self.assertEqual(active.structured_content["total"], 0)
                tasks = await client.call_tool("list_commitments", {
                    "today": "2026-12-17", "scope": "atlas", "limit": 50, "status": "suggested",
                })
                self.assertFalse(tasks.is_error, tasks.content)
                self.assertEqual(tasks.structured_content["total"], 1)
                self.assertEqual(tasks.structured_content["items"][0]["read_page"], {
                    "path": path, "expected_content_sha256": digest,
                })
                self.assertEqual(tasks.structured_content["scheduling"], "not_performed")
                item = tasks.structured_content["items"][0]
                start = await client.call_tool("manage_task", {
                    "action": "track", "operation_id": "start-sdk", "basis": "user_request",
                    "task_id": item["task_id"], "expected_version": item["version"], "read_page": item["read_page"],
                })
                self.assertFalse(start.is_error, start.content)
                self.assertEqual(start.structured_content["status"], "open")
                change = dict(
                    action="complete", operation_id="finish-sdk", basis="user_request",
                    task_id=item["task_id"], expected_version=start.structured_content["version"], read_page=item["read_page"],
                )
                receipt = await client.call_tool("manage_task", change)
                self.assertFalse(receipt.is_error, receipt.content)
                self.assertEqual(receipt.structured_content["status"], "done")
                self.assertEqual(receipt.structured_content["scheduling"], "not_performed")
                again = await client.call_tool("manage_task", change)
                self.assertTrue(again.structured_content["replayed"])
                check = await client.call_tool("list_commitments", {
                    "today": "2026-12-17", "status": "done", "task_id": item["task_id"],
                })
                self.assertEqual(check.structured_content["items"][0]["version"], 2)
                self.assertEqual(raw, (root / path).read_bytes())
                self.assertEqual(head, subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root))

    async def test_sdk_contracts_are_closed_and_include_temporal_evidence_kinds(self) -> None:
        root = self.make_root()
        readonly_vault = Vault(root, openai_enabled=False)
        async with run_uvicorn(
            self.make_app(root, readonly_vault, write_enabled=False)
        ) as running:
            async with mcp_client(f"{running.base_url}/mcp", LOCAL_TOKEN) as client:
                listed = await client.list_tools()
                briefing_result = await client.call_tool(
                    "project_briefing", {"project": "missing-project"}
                )

        tools = {tool.name: tool for tool in listed.tools}
        briefing = tools["project_briefing"]
        self.assertFalse(briefing_result.is_error)
        self.assertIsNone(briefing_result.structured_content["project"])
        briefing_input = briefing.input_schema
        self.assertFalse(briefing_input["additionalProperties"])
        self.assertEqual(briefing_input["required"], ["project"])
        self.assertEqual(briefing_input["properties"]["limit"]["maximum"], 100)
        briefing_output = briefing.output_schema
        evidence_schema = briefing_output["properties"]["changes"]["items"]
        self.assertFalse(evidence_schema["additionalProperties"])
        self.assertIn("claim_started", evidence_schema["properties"]["kind"]["enum"])
        self.assertIn("claim_ended", evidence_schema["properties"]["kind"]["enum"])

        write_vault = Vault(root, write_enabled=True, openai_enabled=False)
        async with run_uvicorn(
            self.make_app(root, write_vault, write_enabled=True)
        ) as running:
            async with mcp_client(f"{running.base_url}/mcp", LOCAL_TOKEN) as client:
                write_tools = {
                    tool.name: tool for tool in (await client.list_tools()).tools
                }
        update_input = write_tools["update_memory"].input_schema
        self.assertFalse(update_input["additionalProperties"])
        self.assertEqual(update_input["properties"]["previous_paths"]["maxItems"], 20)
        self.assertEqual(update_input["properties"]["expected_hashes"]["maxProperties"], 20)
        self.assertEqual(
            update_input["properties"]["expected_hashes"]["additionalProperties"]["pattern"],
            "^[0-9a-f]{64}$",
        )
        for tool_name in ("update_memory", "undo_memory_operation"):
            output = write_tools[tool_name].output_schema
            self.assertFalse(output["additionalProperties"])
            conflicts = output["properties"]["conflicts"]["items"]
            self.assertFalse(conflicts["additionalProperties"])
        self.assertFalse(
            write_tools["undo_memory_operation"].input_schema["additionalProperties"]
        )

    async def test_invalid_sdk_updates_fail_before_mutation(self) -> None:
        root, page, before = self.make_git_root()

        class CountingVault(Vault):
            update_calls = 0

            def update_memory(self, **arguments):
                self.update_calls += 1
                return super().update_memory(**arguments)

        vault = CountingVault(root, write_enabled=True, openai_enabled=False)
        head_before = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        digest = hashlib.sha256(before).hexdigest()
        base = {
            "operation_id": "sdk-update-1",
            "previous_paths": ["wiki/decisions/routing.md"],
            "expected_hashes": {"wiki/decisions/routing.md": digest},
            "title": "Current Routing",
            "content": "Atlas routing uses cobalt.",
            "reason": "The canonical route changed.",
            "scope": "atlas",
            "effective_at": "2026-10-01",
        }
        missing_id = dict(base)
        del missing_id["operation_id"]
        excessive_paths = {
            **base,
            "previous_paths": [f"wiki/decisions/old-{index}.md" for index in range(21)],
            "expected_hashes": {
                f"wiki/decisions/old-{index}.md": "0" * 64
                for index in range(21)
            },
        }
        malformed_hash = {
            **base,
            "expected_hashes": {"wiki/decisions/routing.md": "not-a-sha256"},
        }
        oversized = {**base, "content": "x" * 20001}
        mismatched_hash = {
            **base,
            "expected_hashes": {"wiki/decisions/routing.md": "0" * 64},
        }

        async with run_uvicorn(self.make_app(root, vault, write_enabled=True)) as running:
            async with mcp_client(f"{running.base_url}/mcp", LOCAL_TOKEN) as client:
                for arguments in (missing_id, excessive_paths, malformed_hash, oversized):
                    with self.subTest(keys=sorted(arguments)):
                        result = await client.call_tool("update_memory", arguments)
                        self.assertTrue(result.is_error)
                        self.assertIn("invalid tool arguments", result.content[0].text)
                self.assertEqual(vault.update_calls, 0)
                result = await client.call_tool("update_memory", mismatched_hash)
                self.assertTrue(result.is_error)
                self.assertEqual(vault.update_calls, 1)
                self.assertEqual(page.read_bytes(), before)
                self.assertEqual(
                    subprocess.run(
                        ["git", "rev-parse", "HEAD"],
                        cwd=root,
                        check=True,
                        capture_output=True,
                        text=True,
                    ).stdout.strip(),
                    head_before,
                )

                applied = await client.call_tool("update_memory", base)
                self.assertFalse(applied.is_error, applied.content)
                self.assertEqual(applied.structured_content["outcome"], "applied")
                self.assertNotEqual(page.read_bytes(), before)
                undone = await client.call_tool(
                    "undo_memory_operation",
                    {
                        "operation_id": "sdk-update-1",
                        "undo_id": "sdk-undo-1",
                        "reason": "Verify write-gated operations do not require OpenAI.",
                    },
                )
                self.assertFalse(undone.is_error, undone.content)
                self.assertEqual(undone.structured_content["outcome"], "applied")
                self.assertEqual(page.read_bytes(), before)
                for operation_id in ("sdk-update-1", "sdk-undo-1"):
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

    async def test_read_page_hash_drives_crlf_utf8_update_and_rejects_stale_hash(self) -> None:
        root, page, before = self.make_git_root()
        before = before.replace(b"\n", b"\r\n").replace(
            b"Routing", "Røuting".encode("utf-8")
        )
        page.write_bytes(before)
        subprocess.run(["git", "add", "wiki/decisions/routing.md"], cwd=root, check=True)
        subprocess.run(
            ["git", "commit", "-q", "-m", "seed CRLF UTF-8 page"],
            cwd=root,
            check=True,
            capture_output=True,
        )
        vault = Vault(root, write_enabled=True, openai_enabled=False)
        async with run_uvicorn(self.make_app(root, vault, write_enabled=True)) as running:
            async with mcp_client(f"{running.base_url}/mcp", LOCAL_TOKEN) as client:
                read = await client.call_tool(
                    "read_page", {"path": "wiki/decisions/routing.md"}
                )
                self.assertFalse(read.is_error, read.content)
                self.assertEqual(
                    read.structured_content["content_sha256"],
                    hashlib.sha256(before).hexdigest(),
                )
                self.assertIn("Røuting", read.structured_content["content"])
                self.assertNotIn("\r\n", read.structured_content["content"])
                expected_hash = read.structured_content["content_sha256"]
                arguments = {
                    "operation_id": "sdk-crlf-update",
                    "previous_paths": ["wiki/decisions/routing.md"],
                    "expected_hashes": {
                        "wiki/decisions/routing.md": expected_hash
                    },
                    "title": "Current Routing",
                    "content": "Atlas routing now uses cobalt.",
                    "reason": "The exact page hash came from read_page.",
                    "scope": "atlas",
                    "effective_at": "2026-10-01",
                }
                updated = await client.call_tool("update_memory", arguments)
                self.assertFalse(updated.is_error, updated.content)
                self.assertEqual(updated.structured_content["outcome"], "applied")
                updated_page = page.read_bytes()
                stale = await client.call_tool(
                    "update_memory",
                    {
                        **arguments,
                        "operation_id": "sdk-stale-crlf-update",
                        "title": "Stale Routing",
                        "content": "Atlas routing must not use stale bytes.",
                    },
                )
                self.assertTrue(stale.is_error)
                self.assertEqual(page.read_bytes(), updated_page)
                marker = b"\r\n---\r\n"
                self.assertIn(marker, page.read_bytes())
                self.assertEqual(
                    page.read_bytes().split(marker, 1)[1],
                    before.split(marker, 1)[1],
                )
                undone = await client.call_tool(
                    "undo_memory_operation",
                    {
                        "operation_id": "sdk-crlf-update",
                        "undo_id": "sdk-crlf-undo",
                        "reason": "Restore the exact CRLF UTF-8 preimage.",
                    },
                )
                self.assertFalse(undone.is_error, undone.content)
                self.assertEqual(undone.structured_content["outcome"], "applied")
                self.assertEqual(page.read_bytes(), before)



if __name__ == "__main__":
    unittest.main()
