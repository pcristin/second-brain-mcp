#!/usr/bin/env python3
"""Run a private-safe, read-only smoke against the production HTTP MCP."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Protocol

import httpx2
from mcp import Client, Implementation, types
from mcp.client.streamable_http import streamable_http_client

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import env_file

DEFAULT_QUERY = "Second Brain embeddings SQLite storage decision"
DEFAULT_HTTP_URL = "http://127.0.0.1:8765/mcp"
DEFAULT_ENV_FILE = str(env_file())
DEFAULT_TOKEN_ENV = "SECOND_BRAIN_MCP_HTTP_TOKEN"
REQUIRED_TOOLS = {
    "connector_event_status",
    "health_status",
    "recall_context",
    "query_memory_graph",
    "memory_lifecycle_status",
    "forget_memory",
}


def _load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key, value.strip().strip("\"'"))


class NativeMcpClient(Protocol):
    async def list_tools(self) -> types.ListToolsResult: ...

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
    ) -> types.CallToolResult: ...


async def run_smoke(
    client: NativeMcpClient,
    query: str = DEFAULT_QUERY,
) -> dict[str, Any]:
    async def call(
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        result = await client.call_tool(name, arguments)
        if result.is_error:
            raise RuntimeError(f"{name} returned a tool error")
        structured = result.structured_content
        if not isinstance(structured, dict):
            raise RuntimeError(
                f"{name} returned invalid structured content"
            )
        return structured

    listed = await client.list_tools()
    tool_names = {tool.name for tool in listed.tools}
    missing = sorted(REQUIRED_TOOLS - tool_names)
    if missing:
        raise RuntimeError(f"missing required tools: {missing}")

    health = await call("health_status", {})
    if health.get("retrieval", {}).get("fresh") is not True:
        raise RuntimeError(
            "production retrieval index is stale; explicitly call "
            "rebuild_retrieval_index, then rerun the smoke"
        )
    fast = await call(
        "recall_context",
        {"query": query, "limit": 3, "mode": "fast"},
    )
    balanced = await call(
        "recall_context",
        {"query": query, "limit": 3, "mode": "balanced"},
    )
    graph = await call(
        "query_memory_graph",
        {"entity": "user", "limit": 2},
    )
    lifecycle = await call("memory_lifecycle_status", {})
    if fast.get("mode_used") != "fast" or fast.get("degraded"):
        raise RuntimeError("fast recall smoke degraded")
    if (
        balanced.get("mode_used") != "balanced"
        or balanced.get("degraded")
    ):
        raise RuntimeError("balanced recall smoke degraded")
    if balanced.get("rerank_status") != "succeeded":
        raise RuntimeError(
            "balanced recall reranker did not succeed"
        )

    return {
        "passed": True,
        "tool_count": len(tool_names),
        "health": {
            "retrieval_fresh": True,
            "retrieval_policy_version": health.get(
                "retrieval",
                {},
            ).get("retrieval_policy_version"),
        },
        "fast": {
            "timings": fast.get("stage_timings_ms"),
        },
        "balanced": {
            "rerank_status": balanced.get("rerank_status"),
            "timings": balanced.get("stage_timings_ms"),
        },
        "graph": {
            "claims": len(graph.get("claims", [])),
            "relationships": len(graph.get("relationships", [])),
        },
        "lifecycle": {
            "expiry_candidates": len(
                lifecycle.get("expiry_candidates", [])
            ),
            "tombstones": lifecycle.get("tombstones"),
        },
    }


async def run_production_smoke(
    url: str,
    token: str,
    *,
    timeout: float,
    query: str,
) -> dict[str, Any]:
    """Connect through the official authenticated HTTP client and run probes."""
    async with httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {token}"},
        timeout=httpx2.Timeout(timeout),
    ) as http_client:
        transport = streamable_http_client(url, http_client=http_client)
        async with Client(
            transport,
            mode="legacy",
            read_timeout_seconds=timeout,
            client_info=Implementation(
                name="second-brain-production-smoke", version="2"
            ),
        ) as client:
            report = await run_smoke(client, query)
            report["protocol_version"] = client.protocol_version
            return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_HTTP_URL)
    parser.add_argument(
        "--env-file",
        type=Path,
        default=Path(DEFAULT_ENV_FILE),
    )
    parser.add_argument("--token-env", default=DEFAULT_TOKEN_ENV)
    parser.add_argument(
        "--timeout",
        type=float,
        default=300,
        help="read timeout in seconds (default: 300)",
    )
    parser.add_argument("--query", default=DEFAULT_QUERY)
    return parser


def _safe_error(exc: Exception, token: str) -> str:
    cause: BaseException = exc
    while isinstance(cause, BaseExceptionGroup) and cause.exceptions:
        cause = cause.exceptions[0]
    message = str(cause).replace(token, "[redacted]")
    return message or exc.__class__.__name__


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _load_env_file(args.env_file)
    token = os.environ.get(args.token_env)
    if not token:
        parser.error(
            f"missing token environment variable: {args.token_env}"
        )
    try:
        report = asyncio.run(
            run_production_smoke(
                args.url,
                token,
                timeout=args.timeout,
                query=args.query,
            )
        )
    except Exception as exc:
        print(f"production MCP smoke failed: {_safe_error(exc, token)}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
