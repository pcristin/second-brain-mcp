from __future__ import annotations

import asyncio
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from typing import Any
from unittest.mock import patch

from mcp import types
from mcp_types.version import LATEST_HANDSHAKE_VERSION

from scripts.smoke_production_mcp import (
    REQUIRED_TOOLS,
    build_parser,
    main,
    run_production_smoke,
    run_smoke,
)
from second_brain_mcp.native_server import (
    NativeServerSettings,
    create_app,
)
from second_brain_mcp.vault import Vault
from tests.native_mcp_test_support import run_uvicorn
from tests.second_brain_test_support import RerankingOpenAIClient


class FakeNativeMcpClient:
    def __init__(
        self,
        *,
        missing: str = "",
        retrieval_fresh: bool = True,
    ) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.missing = missing
        self.retrieval_fresh = retrieval_fresh

    async def list_tools(self) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(name=name, inputSchema={})
                for name in sorted(REQUIRED_TOOLS - {self.missing})
            ]
        )

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
    ) -> types.CallToolResult:
        self.calls.append((name, arguments))
        payloads = {
            "health_status": {
                "retrieval": {
                    "fresh": self.retrieval_fresh,
                    "retrieval_policy_version": 2,
                }
            },
            "recall_context": {
                "mode_used": arguments.get("mode", "fast"),
                "degraded": False,
                "rerank_status": "succeeded",
                "stage_timings_ms": {"total": 25},
            },
            "query_memory_graph": {
                "claims": [],
                "relationships": [],
            },
            "memory_lifecycle_status": {
                "expiry_candidates": [],
                "tombstones": 0,
            },
        }
        return types.CallToolResult(
            content=[types.TextContent(text="private-safe test result")],
            structuredContent=payloads[name],
        )


class ProductionSmokeTests(unittest.TestCase):
    def test_connector_status_is_a_required_production_tool(self) -> None:
        self.assertIn("connector_event_status", REQUIRED_TOOLS)

    def test_script_help_runs_directly(self) -> None:
        root = Path(__file__).resolve().parents[1]

        result = subprocess.run(
            [
                sys.executable,
                str(root / "scripts" / "smoke_production_mcp.py"),
                "--help",
            ],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--env-file", result.stdout)
        self.assertIn("--timeout", result.stdout)
        self.assertIn("300", result.stdout)
        self.assertEqual(build_parser().parse_args([]).timeout, 300)

    def test_smoke_uses_only_read_only_tools(self) -> None:
        client = FakeNativeMcpClient()

        report = asyncio.run(run_smoke(client))

        tool_names = [name for name, _ in client.calls]
        self.assertTrue(report["passed"])
        self.assertEqual(
            tool_names,
            [
                "health_status",
                "recall_context",
                "recall_context",
                "query_memory_graph",
                "memory_lifecycle_status",
            ],
        )
        self.assertNotIn("rebuild_retrieval_index", tool_names)

    def test_smoke_rejects_a_missing_required_tool(self) -> None:
        with self.assertRaisesRegex(
            RuntimeError,
            "missing required tools",
        ):
            asyncio.run(
                run_smoke(
                    FakeNativeMcpClient(missing="query_memory_graph")
                )
            )

    def test_smoke_rejects_stale_health_before_recall(self) -> None:
        client = FakeNativeMcpClient(retrieval_fresh=False)

        with self.assertRaisesRegex(
            RuntimeError,
            "explicitly call rebuild_retrieval_index",
        ):
            asyncio.run(run_smoke(client))

        tool_names = [name for name, _ in client.calls]
        self.assertEqual(tool_names, ["health_status"])

    def test_cli_sanitizes_token_from_nested_connection_failure(self) -> None:
        token = "local-secret-token"

        async def fail_smoke(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            raise ExceptionGroup(
                "official client shutdown",
                [RuntimeError(f"connection rejected {token}")],
            )

        stderr = io.StringIO()
        with (
            patch.dict(os.environ, {"SMOKE_TEST_TOKEN": token}),
            patch(
                "scripts.smoke_production_mcp._load_env_file"
            ),
            patch(
                "scripts.smoke_production_mcp.run_production_smoke",
                side_effect=fail_smoke,
            ),
            redirect_stderr(stderr),
        ):
            exit_code = main(["--token-env", "SMOKE_TEST_TOKEN"])

        self.assertEqual(exit_code, 1)
        self.assertIn("production MCP smoke failed", stderr.getvalue())
        self.assertIn("connection rejected [redacted]", stderr.getvalue())
        self.assertIn("[redacted]", stderr.getvalue())
        self.assertNotIn(token, stderr.getvalue())


class ProductionSmokeOfficialClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_native_server_uses_official_connection_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "vault"
            (root / "wiki").mkdir(parents=True)
            (root / "wiki" / "index.md").write_text(
                "# Wiki Index\n", encoding="utf-8"
            )
            (root / "wiki" / "log.md").write_text(
                "# Log\n", encoding="utf-8"
            )
            (root / "wiki" / "projects").mkdir()
            (root / "wiki" / "projects" / "durable-memory.md").write_text(
                "# Durable Memory\n\nDurable memory retrieval fixture.\n",
                encoding="utf-8",
            )
            # Exercise actual reranking with two hits. Unrelated recent index
            # and log pages must never supply the second candidate.
            (root / "wiki" / "projects" / "memory-recovery.md").write_text(
                "# Durable Memory Recovery\n\nRestore durable memory from backup.\n",
                encoding="utf-8",
            )
            token = "local-smoke-token-0123456789abcdef"
            settings = NativeServerSettings.from_env(
                {
                    "SECOND_BRAIN_MCP_HTTP_TOKEN": token,
                    "SECOND_BRAIN_ROOT": str(root),
                    "SECOND_BRAIN_MCP_ENABLE_WRITE": "true",
                    "SECOND_BRAIN_MCP_ENABLE_OPENAI": "true",
                }
            )
            vault = Vault(
                root,
                write_enabled=True,
                openai_enabled=True,
                openai_client=RerankingOpenAIClient({}),
            )
            vault.rebuild_retrieval_index()
            vault.reindex_embeddings()
            async with run_uvicorn(create_app(settings, vault)) as running:
                report = await asyncio.wait_for(
                    run_production_smoke(
                        f"{running.base_url}/mcp",
                        token,
                        timeout=5,
                        query="durable memory",
                    ),
                    timeout=10,
                )

        self.assertTrue(report["passed"])
        self.assertEqual(
            report["protocol_version"], LATEST_HANDSHAKE_VERSION
        )
