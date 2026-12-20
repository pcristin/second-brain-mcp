"""Real-server metrics behavior for the native MCP transport."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import tempfile
import unittest

import httpx2

from second_brain_mcp.metrics import METRICS_LOG_REL
from second_brain_mcp.native_server import (
    NativeServerSettings,
    _HttpRequestMetricsMiddleware,
    create_app,
)
from second_brain_mcp.vault import Vault
from tests.native_mcp_test_support import mcp_client, run_uvicorn


PRIMARY_TOKEN = "t" * 32


class _RecordMessages(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


class NativeMcpMetricsTests(unittest.IsolatedAsyncioTestCase):
    def make_settings(self, **overrides: str) -> NativeServerSettings:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name) / "vault"
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "index.md").write_text(
            "# Wiki Index\n", encoding="utf-8"
        )
        (root / "wiki" / "concepts" / "memory.md").write_text(
            "# Memory\nDurable agent memory.\n", encoding="utf-8"
        )
        return NativeServerSettings.from_env(
            {
                "SECOND_BRAIN_MCP_HTTP_TOKEN": PRIMARY_TOKEN,
                "SECOND_BRAIN_ROOT": str(root),
                **overrides,
            }
        )

    async def test_cancelled_request_is_recorded_once_and_reraised(
        self,
    ) -> None:
        request_secret = "TOP-SECRET-CANCELLED-REQUEST"
        for response_started in (False, True):
            with self.subTest(response_started=response_started):
                settings = self.make_settings()
                entered = asyncio.Event()

                async def cancelled_app(_scope, _receive, send) -> None:
                    if response_started:
                        await send(
                            {
                                "type": "http.response.start",
                                "status": 200,
                                "headers": [],
                            }
                        )
                    entered.set()
                    await asyncio.Future()

                middleware = _HttpRequestMetricsMiddleware(
                    cancelled_app,
                    root=settings.root,
                    path="/mcp",
                )

                async def receive():
                    return {"type": "http.disconnect"}

                async def send(_message) -> None:
                    return None

                request = asyncio.create_task(
                    middleware(
                        {
                            "type": "http",
                            "method": "POST",
                            "path": "/mcp",
                            "query_string": request_secret.encode("utf-8"),
                            "headers": [
                                (
                                    b"authorization",
                                    f"Bearer {request_secret}".encode("utf-8"),
                                )
                            ],
                        },
                        receive,
                        send,
                    )
                )
                await asyncio.wait_for(entered.wait(), timeout=1)
                request.cancel()

                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(request, timeout=1)

                status = Vault(settings.root).metrics_status()
                self.assertEqual(status["http_requests"]["total"], 1)
                event = next(
                    event
                    for event in status["recent_events"]
                    if event.get("event") == "http_request"
                )
                self.assertEqual(event["status"], 499)
                self.assertFalse(event["ok"])
                self.assertEqual(event["error"], "cancelled")
                self.assertGreaterEqual(event["duration_ms"], 0)
                self.assertNotIn(request_secret, json.dumps(status))
                self.assertNotIn(
                    request_secret,
                    (settings.root / METRICS_LOG_REL).read_text(
                        encoding="utf-8"
                    ),
                )

    async def test_authorized_tool_and_metrics_status_report_http_and_tool_work(
        self,
    ) -> None:
        settings = self.make_settings()
        app = create_app(settings)

        async with run_uvicorn(app) as running:
            async with mcp_client(
                f"{running.base_url}/mcp", PRIMARY_TOKEN
            ) as client:
                search = await client.call_tool(
                    "search_wiki", {"query": "durable"}
                )
                reported = await client.call_tool("metrics_status", {})

        self.assertFalse(search.is_error, search.content)
        self.assertFalse(reported.is_error, reported.content)
        exposed = reported.structured_content
        self.assertGreaterEqual(exposed["http_requests"]["total"], 1)
        self.assertGreaterEqual(
            exposed["http_requests"]["by_status"]["200"], 1
        )
        self.assertEqual(exposed["tool_calls"]["total"], 1)
        self.assertEqual(
            exposed["tool_calls"]["by_tool"]["search_wiki"]["ok"], 1
        )
        self.assertNotIn("metrics_status", exposed["tool_calls"]["by_tool"])

        final_status = Vault(settings.root).metrics_status()
        self.assertGreater(
            final_status["http_requests"]["total"],
            exposed["http_requests"]["total"],
        )
        self.assertEqual(final_status["tool_calls"], exposed["tool_calls"])
        successful_http = [
            event
            for event in final_status["recent_events"]
            if event.get("event") == "http_request"
            and event.get("status") == 200
        ]
        self.assertTrue(successful_http)
        self.assertTrue(all(event["ok"] for event in successful_http))
        self.assertTrue(all(event["path"] == "/mcp" for event in successful_http))
        self.assertTrue(
            all(event["duration_ms"] >= 0 for event in successful_http)
        )

    async def test_unexpected_handler_failure_is_private_at_every_boundary(
        self,
    ) -> None:
        sentinel = "PRIVATE-PROVIDER-SENTINEL-/vault/secret-token"

        class FailingCaptureVault(Vault):
            def capture_memory(self, **_arguments):
                raise OSError(f"provider failed with {sentinel}")

        settings = self.make_settings(
            SECOND_BRAIN_MCP_ENABLE_WRITE="1",
            SECOND_BRAIN_MCP_ENABLE_OPENAI="1",
        )
        vault = FailingCaptureVault(
            settings.root,
            write_enabled=True,
            openai_enabled=True,
        )
        app = create_app(settings, vault)

        async with run_uvicorn(app) as running:
            async with mcp_client(
                f"{running.base_url}/mcp", PRIMARY_TOKEN
            ) as client:
                result = await client.call_tool(
                    "capture_memory", {"content": "Ordinary public input.", "purpose": "record"}
                )

        self.assertTrue(result.is_error)
        self.assertEqual(result.content[0].text, "internal tool error")
        self.assertEqual(
            result.structured_content,
            {
                "error": "internal tool error",
                "outcome": "system_failure",
                "degraded": False,
                "degraded_reasons": [],
            },
        )
        audit_text = (
            settings.root / ".second-brain-cache" / "audit.jsonl"
        ).read_text(encoding="utf-8")
        self.assertIn('"error": "internal tool error"', audit_text)
        self.assertNotIn(sentinel, audit_text)

        metrics = vault.metrics_status()
        serialized_metrics = json.dumps(metrics, sort_keys=True)
        self.assertEqual(metrics["tool_calls"]["error"], 1)
        self.assertEqual(
            metrics["tool_calls"]["by_tool"]["capture_memory"]["error"], 1
        )
        self.assertNotIn(sentinel, serialized_metrics)
        for path in (settings.root / ".second-brain-cache").rglob("*"):
            if path.is_file():
                self.assertNotIn(
                    sentinel,
                    path.read_text(encoding="utf-8", errors="replace"),
                )

    async def test_rejected_requests_are_counted_without_secret_leakage(
        self,
    ) -> None:
        settings = self.make_settings()
        app = create_app(settings)
        bearer_secret = "TOP-SECRET-BEARER-FOR-METRICS-TEST"
        body_secret = "TOP-SECRET-BODY-FOR-METRICS-TEST"
        captured = _RecordMessages()
        watched_loggers = [
            logging.getLogger("second_brain_mcp"),
            logging.getLogger("mcp.server"),
        ]
        previous_levels = [logger.level for logger in watched_loggers]
        for logger in watched_loggers:
            logger.setLevel(logging.DEBUG)
            logger.addHandler(captured)

        try:
            async with run_uvicorn(app) as running:
                async with httpx2.AsyncClient() as client:
                    unauthorized = await client.post(
                        f"{running.base_url}/mcp",
                        headers={
                            "Authorization": f"Bearer {bearer_secret}",
                            "Content-Type": "application/json",
                        },
                        json={"private": body_secret},
                    )
                    oversized = await client.post(
                        f"{running.base_url}/mcp",
                        headers={
                            "Authorization": f"Bearer {PRIMARY_TOKEN}",
                            "Content-Type": "application/json",
                        },
                        content=(
                            body_secret.encode("utf-8")
                            + b"x" * (1024 * 1024 + 1)
                        ),
                    )
        finally:
            for logger, previous_level in zip(
                watched_loggers, previous_levels, strict=True
            ):
                logger.removeHandler(captured)
                logger.setLevel(previous_level)

        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(oversized.status_code, 413)
        status = Vault(settings.root).metrics_status()
        self.assertEqual(status["http_requests"]["total"], 2)
        self.assertEqual(status["http_requests"]["by_method"], {"POST": 2})
        self.assertEqual(
            status["http_requests"]["by_status"], {"401": 1, "413": 1}
        )
        self.assertEqual(status["tool_calls"]["total"], 0)

        http_events = [
            event
            for event in status["recent_events"]
            if event.get("event") == "http_request"
        ]
        self.assertEqual(len(http_events), 2)
        self.assertEqual(
            {event["status"]: event["error"] for event in http_events},
            {401: "unauthorized", 413: "client_error"},
        )
        self.assertTrue(all(event["ok"] is False for event in http_events))
        self.assertTrue(all(event["path"] == "/mcp" for event in http_events))
        self.assertTrue(all(event["duration_ms"] >= 0 for event in http_events))

        persisted = (settings.root / METRICS_LOG_REL).read_text(
            encoding="utf-8"
        )
        serialized = json.dumps(status)
        logs = "\n".join(captured.messages)
        for secret in (bearer_secret, body_secret):
            self.assertNotIn(secret, persisted)
            self.assertNotIn(secret, serialized)
            self.assertNotIn(secret, logs)


if __name__ == "__main__":
    unittest.main()
