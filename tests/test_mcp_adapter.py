"""In-process official SDK tests for the transport-neutral MCP adapter."""

from __future__ import annotations

import asyncio
import gc
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from mcp import Client
from mcp import types as mcp_types
from mcp.shared.exceptions import MCPError

from second_brain_mcp.mcp_adapter import create_sdk_server
from second_brain_mcp.vault import Vault


DEFAULT_TOOL_NAMES = {
    "get_memory_catalog",
    "assess_novelty",
    "verify_consolidation",
    "resolve_entity",
    "verify_answer",
    "answer_context",
    "connect_source_to_projects",
    "connector_event_status",
    "embedding_status",
    "health_status",
    "garden_memory",
    "hybrid_search_wiki",
    "lint_vault",
    "list_commitments",
    "list_records",
    "project_catchup",
    "periodic_review",
    "personal_agenda",
    "daily_briefing",
    "inventory_status",
    "troubleshoot",
    "situation_overview",
    "check_conditions",
    "list_recent",
    "list_reviews",
    "list_projects",
    "preview_triage",
    "triage_status",
    "memory_lifecycle_status",
    "metrics_status",
    "project_briefing",
    "query_memory_graph",
    "read_page",
    "rebuild_retrieval_index",
    "recall_context",
    "search_sources",
    "search_wiki",
}

SEARCH_WIKI_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "title": {"type": "string"},
                    "score": {"type": "number"},
                    "snippets": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "line": {"type": "integer"},
                                "text": {"type": "string"},
                            },
                            "required": ["line", "text"],
                            "additionalProperties": False,
                        },
                    },
                    "matches": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": ["path", "title", "score", "snippets", "matches"],
                "additionalProperties": False,
            },
        },
        "total": {"type":"integer","minimum":0},
        "next_cursor": {"type":"string"},
        "snapshot_sha256": {"type":"string","pattern":"^[0-9a-f]{64}$"},
        "candidate_limit": {"type":"integer"},
        "status": {"type":"string","enum":["ok","stale_cursor"]},
    },
    "required": ["items"],
    "additionalProperties": False,
}


class McpAdapterTests(unittest.IsolatedAsyncioTestCase):
    def make_root(self) -> Path:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name) / "vault"
        (root / "wiki").mkdir(parents=True)
        (root / "wiki" / "index.md").write_text(
            "# Wiki Index\n", encoding="utf-8"
        )
        (root / "wiki" / "log.md").write_text("# Log\n", encoding="utf-8")
        return root

    async def test_lists_exact_catalog_contracts_as_sdk_models(self) -> None:
        server = create_sdk_server(Vault(self.make_root()))

        async with Client(server, mode="legacy") as client:
            listed = await client.list_tools()

        self.assertIsInstance(listed, mcp_types.ListToolsResult)
        self.assertEqual({tool.name for tool in listed.tools}, DEFAULT_TOOL_NAMES)
        search_tool = next(
            tool for tool in listed.tools if tool.name == "search_wiki"
        )
        self.assertEqual(
            search_tool.annotations.model_dump(by_alias=True),
            {
                "title": None,
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        )
        self.assertEqual(search_tool.output_schema, SEARCH_WIKI_OUTPUT_SCHEMA)

    async def test_new_sessions_receive_write_receipt_guidance(self) -> None:
        server = create_sdk_server(Vault(self.make_root(), write_enabled=True, openai_enabled=True))
        async with Client(server, mode="legacy") as client:
            self.assertIn("receipt", client.instructions)
            self.assertIn("unconfirmed", client.instructions)
            descriptions = {tool.name: tool.description for tool in (await client.list_tools()).tools}
        for name, fields in {
            "capture_memory": ("recording.status", "retained_durable", "requested_action", "review_id", "sensitive_content"),
            "save_memory": ("commit.committed", "duplicate_of"),
            "append_review": ("commit.committed", "review_id"),
        }.items():
            for field in fields:
                with self.subTest(tool=name, field=field):
                    self.assertIn(field, descriptions[name])

    async def test_task_policy_reaches_both_initialize_and_individual_tools(self) -> None:
        server = create_sdk_server(Vault(self.make_root(), write_enabled=True))
        async with Client(server, mode="legacy") as client:
            for phrase in ("plain notes", "list_commitments", "manage_task", "suggested", "verified"):
                self.assertIn(phrase, client.instructions)
            descriptions = {tool.name: tool.description for tool in (await client.list_tools()).tools}
            for name in ("save_memory", "capture_memory", "update_memory"):
                self.assertIn("checklist", descriptions[name])
                self.assertIn("manage_task", descriptions[name])
            self.assertIn("list_commitments", descriptions["project_briefing"])
            self.assertIn("suggested", descriptions["list_commitments"])
            self.assertIn("ordinary preferences", descriptions["manage_record"])
            self.assertIn("track", descriptions["manage_task"])

    async def test_calls_tool_and_preserves_result_semantics(self) -> None:
        root = self.make_root()
        (root / "wiki" / "concepts").mkdir()
        (root / "wiki" / "concepts" / "memory.md").write_text(
            "# Memory\nDurable agent memory.\n", encoding="utf-8"
        )
        server = create_sdk_server(Vault(root))

        async with Client(server, mode="legacy") as client:
            result = await client.call_tool(
                "search_wiki", {"query": "durable"}
            )

        self.assertIsInstance(result, mcp_types.CallToolResult)
        self.assertFalse(result.is_error)
        self.assertEqual(
            result.structured_content["items"][0]["path"],
            "wiki/concepts/memory.md",
        )
        self.assertEqual(
            json.loads(result.content[0].text), result.structured_content
        )

    async def test_verify_answer_is_callable_without_write_access(self) -> None:
        from second_brain_mcp.triage_config import TriageConfig
        server = create_sdk_server(Vault(self.make_root(), triage_config=TriageConfig(enabled=False)))
        async with Client(server, mode="legacy") as client:
            result = await client.call_tool("verify_answer", {"query": "A fact", "evidence_paths": ["wiki/missing.md"]})
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content["status"], "disabled")
        self.assertFalse(result.structured_content["sources"][0]["usable"])

    async def test_complete_answer_with_restricted_source_through_sdk(self):
        import os
        from unittest.mock import patch
        root = self.make_root()
        path = "wiki/decision.md"
        (root / path).write_text("---\nprivacy: sensitive\n---\nAn unshared gallery decision.")
        with patch.dict(os.environ, SECOND_BRAIN_ANSWER_PROVIDER="luna"):
            server = create_sdk_server(Vault(root, openai_enabled=False))
            async with Client(server, mode="legacy") as client:
                tools = {t.name: t for t in (await client.list_tools()).tools}
                self.assertIn("complete_answer", tools["verify_answer"].input_schema["properties"])
                result = await client.call_tool("verify_answer", {
                    "complete_answer": True, "query": "Gallery decision", "evidence_paths": [path],
                    "claims": [{"text": "Gallery open", "citation_paths": [path]}],
                })
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content["warnings"], ["source_excluded"])
                self.assertEqual(result.structured_content["claims"], [])
                self.assertNotIn("unshared", json.dumps(result.structured_content))

    async def test_workflow_tools_callable_without_write_access(self) -> None:
        from second_brain_mcp.triage_config import TriageConfig
        server=create_sdk_server(Vault(self.make_root(),triage_config=TriageConfig(enabled=False)))
        cases={'assess_novelty':{'source_path':'raw/sources/new.md','comparison_paths':['wiki/a.md']},
               'verify_consolidation':{'source_paths':['wiki/a.md'],'draft_text':'An exact draft'},
               'resolve_entity':{'mention':'Atlas','context':'A project','candidate_paths':['wiki/a.md']}}
        async with Client(server,mode="legacy") as client:
            for name,args in cases.items():
                result=await client.call_tool(name,args)
                self.assertFalse(result.is_error,name)
                self.assertEqual(result.structured_content['status'],'disabled',name)

    async def test_executor_failures_remain_tool_errors(self) -> None:
        server = create_sdk_server(Vault(self.make_root()))

        async with Client(server, mode="legacy") as client:
            result = await client.call_tool("search_wiki", {"query": 7})

        self.assertTrue(result.is_error)
        self.assertIsNone(result.structured_content)
        self.assertIn("invalid tool arguments", result.content[0].text)
        self.assertIn("expected string", result.content[0].text)

    async def test_unknown_tool_is_invalid_params_protocol_error(self) -> None:
        server = create_sdk_server(Vault(self.make_root()))

        async with Client(server, mode="legacy") as client:
            with self.assertRaises(MCPError) as caught:
                await client.call_tool("not_a_real_tool", {})

        self.assertEqual(caught.exception.error.code, mcp_types.INVALID_PARAMS)
        self.assertEqual(caught.exception.error.message, "invalid params")

    async def test_slow_sync_calls_use_worker_threads_without_blocking_loop(
        self,
    ) -> None:
        started = [threading.Event(), threading.Event()]
        release = threading.Event()
        state_lock = threading.Lock()
        call_count = 0
        worker_threads: list[int] = []

        class SlowVault(Vault):
            def search_wiki(self, query: str):
                nonlocal call_count
                with state_lock:
                    call_index = call_count
                    call_count += 1
                    worker_threads.append(threading.get_ident())
                started[call_index].set()
                release.wait(timeout=1.0)
                return []

        server = create_sdk_server(SlowVault(self.make_root()), max_concurrency=2)
        main_thread = threading.get_ident()

        async with Client(server, mode="legacy") as client:
            calls = [
                asyncio.create_task(
                    client.call_tool("search_wiki", {"query": query})
                )
                for query in ("first", "second")
            ]
            started_at = time.monotonic()
            try:
                while not all(event.is_set() for event in started):
                    self.assertLess(time.monotonic() - started_at, 0.5)
                    await asyncio.sleep(0.005)

                immediate_ran = False

                async def immediate() -> None:
                    nonlocal immediate_ran
                    await asyncio.sleep(0)
                    immediate_ran = True

                await asyncio.wait_for(immediate(), timeout=0.1)
                self.assertTrue(immediate_ran)
            finally:
                release.set()

            results = await asyncio.gather(*calls)

        self.assertEqual(len(set(worker_threads)), 2)
        self.assertNotIn(main_thread, worker_threads)
        self.assertTrue(
            all(not result.is_error for result in results),
            [result.model_dump(by_alias=True) for result in results],
        )

    async def test_worker_thread_concurrency_respects_configured_bound(
        self,
    ) -> None:
        state_lock = threading.Lock()
        active_calls = 0
        maximum_active_calls = 0

        class CountingVault(Vault):
            def search_wiki(self, query: str):
                nonlocal active_calls, maximum_active_calls
                with state_lock:
                    active_calls += 1
                    maximum_active_calls = max(
                        maximum_active_calls, active_calls
                    )
                try:
                    time.sleep(0.025)
                    return []
                finally:
                    with state_lock:
                        active_calls -= 1

        server = create_sdk_server(
            CountingVault(self.make_root()), max_concurrency=1
        )

        async with Client(server, mode="legacy") as client:
            results = await asyncio.gather(
                *(
                    client.call_tool("search_wiki", {"query": str(index)})
                    for index in range(3)
                )
            )

        self.assertEqual(maximum_active_calls, 1)
        self.assertTrue(all(not result.is_error for result in results))

    async def test_cancelled_call_holds_capacity_until_worker_exits(
        self,
    ) -> None:
        first_started = threading.Event()
        release_first = threading.Event()
        second_started = threading.Event()

        class CancellationVault(Vault):
            def search_wiki(self, query: str):
                if query == "first":
                    first_started.set()
                    release_first.wait(timeout=1.0)
                else:
                    second_started.set()
                return []

            def audit_tool_call(self, name, arguments, **kwargs):
                if arguments.get("query") == "first":
                    raise RuntimeError("cancelled worker failed during audit")

        server = create_sdk_server(
            CancellationVault(self.make_root()), max_concurrency=1
        )
        handler = server._request_handlers["tools/call"].handler
        first_call = asyncio.create_task(
            handler(
                None,
                mcp_types.CallToolRequestParams(
                    name="search_wiki", arguments={"query": "first"}
                ),
            )
        )
        second_call = None
        leaked_exceptions: list[dict[str, object]] = []
        loop = asyncio.get_running_loop()
        previous_exception_handler = loop.get_exception_handler()
        loop.set_exception_handler(
            lambda _loop, context: leaked_exceptions.append(context)
        )

        try:
            while not first_started.is_set():
                await asyncio.sleep(0.005)

            first_call.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(first_call, timeout=0.1)

            second_call = asyncio.create_task(
                handler(
                    None,
                    mcp_types.CallToolRequestParams(
                        name="search_wiki", arguments={"query": "second"}
                    ),
                )
            )
            await asyncio.sleep(0.05)
            self.assertFalse(second_started.is_set())

            release_first.set()
            while not second_started.is_set():
                await asyncio.sleep(0.005)
            result = await second_call
            self.assertFalse(result.is_error)

            del first_call
            gc.collect()
            await asyncio.sleep(0)
            self.assertEqual(leaked_exceptions, [])
        finally:
            release_first.set()
            if second_call is not None and not second_call.done():
                await second_call
            loop.set_exception_handler(previous_exception_handler)


if __name__ == "__main__":
    unittest.main()
