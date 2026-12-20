"""Configuration and real-socket tests for the native MCP daemon."""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import httpx2
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette

from second_brain_mcp.native_server import (
    NativeServerSettings,
    create_app,
    main,
)
from second_brain_mcp.vault import Vault
from tests.native_mcp_test_support import mcp_client, run_uvicorn


PRIMARY_TOKEN = "t" * 32
PREVIOUS_TOKEN = "o" * 32
TOKEN_ENV = {"SECOND_BRAIN_MCP_HTTP_TOKEN": PRIMARY_TOKEN}


class NativeMcpTransportTests(unittest.IsolatedAsyncioTestCase):
    def make_root(self) -> Path:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name) / "vault"
        (root / "wiki").mkdir(parents=True)
        (root / "wiki" / "index.md").write_text(
            "# Wiki Index\n", encoding="utf-8"
        )
        return root

    def settings(self, **overrides: str) -> NativeServerSettings:
        return NativeServerSettings.from_env(
            {
                **TOKEN_ENV,
                "SECOND_BRAIN_ROOT": str(self.make_root()),
                **overrides,
            }
        )

    def test_default_stateful_session_has_no_idle_expiry(self) -> None:
        app = create_app(self.settings())
        manager = app.routes[0].endpoint.app.session_manager

        self.assertIs(type(manager), StreamableHTTPSessionManager)
        self.assertIsNone(manager.session_idle_timeout)

    async def assert_server_healthy(self, base_url: str, token: str) -> None:
        async with mcp_client(f"{base_url}/mcp", token) as client:
            result = await client.call_tool("health_status", {})
        self.assertFalse(result.is_error, result.content)

    async def assert_server_responsive(self, base_url: str, token: str) -> None:
        async with mcp_client(f"{base_url}/mcp", token) as client:
            listed = await client.list_tools()
        self.assertTrue(listed.tools)

    async def test_constructs_stateful_sdk_app_and_serves_official_client(
        self,
    ) -> None:
        settings = self.settings(
            SECOND_BRAIN_MCP_HTTP_TOKEN_PREVIOUS=PREVIOUS_TOKEN
        )
        app = create_app(settings)

        self.assertIsInstance(app, Starlette)
        self.assertEqual([route.path for route in app.routes], ["/mcp", "/healthz"])
        async with run_uvicorn(app) as running:
            async with mcp_client(
                f"{running.base_url}/mcp", PREVIOUS_TOKEN
            ) as client:
                listed = await client.list_tools()
                result = await client.call_tool("health_status", {})

            self.assertIn("health_status", {tool.name for tool in listed.tools})
            self.assertFalse(result.is_error, result.content)
            self.assertFalse(running.task.done())

    async def test_abandoned_stateful_session_expires_and_server_stays_healthy(
        self,
    ) -> None:
        app = create_app(
            self.settings(
                SECOND_BRAIN_MCP_SESSION_IDLE_TIMEOUT_SECONDS="0.1"
            )
        )
        manager = app.routes[0].endpoint.app.session_manager
        self.assertIs(type(manager), StreamableHTTPSessionManager)
        self.assertEqual(manager.session_idle_timeout, 0.1)

        async with run_uvicorn(app) as running:
            async with httpx2.AsyncClient(
                headers={
                    "Authorization": f"Bearer {PRIMARY_TOKEN}",
                    "Accept": "application/json, text/event-stream",
                },
                timeout=httpx2.Timeout(2.0),
            ) as client:
                initialized = await client.post(
                    f"{running.base_url}/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {},
                            "clientInfo": {
                                "name": "abandoned-session-test",
                                "version": "1",
                            },
                        },
                    },
                )

            self.assertEqual(initialized.status_code, 200, initialized.text)
            session_id = initialized.headers["mcp-session-id"]
            self.assertIn(session_id, manager._server_instances)

            deadline = time.monotonic() + 2.0
            while manager._server_instances and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            self.assertEqual(manager._server_instances, {})
            self.assertEqual(manager._session_owners, {})

            async with httpx2.AsyncClient() as client:
                health = await client.get(f"{running.base_url}/healthz")
            self.assertEqual(health.status_code, 200)
            self.assertEqual(health.json(), {"status": "ok"})
            self.assertFalse(running.task.done())

    async def test_incompatible_sdk_session_manager_shape_fails_closed(
        self,
    ) -> None:
        def incompatible_app(server, **_kwargs):
            server._session_manager = object()
            return Starlette()

        with (
            patch(
                "mcp.server.Server.streamable_http_app",
                new=incompatible_app,
            ),
            self.assertRaisesRegex(
                RuntimeError, "incompatible MCP SDK session manager"
            ),
        ):
            create_app(self.settings())

    async def test_transport_security_accepts_expected_and_rejects_untrusted_headers(
        self,
    ) -> None:
        app = create_app(self.settings(SECOND_BRAIN_MCP_PUBLIC_URL="https://mcp.example.org"))
        superseded_host = ".".join(("mcp", "untrusted.example.org"))

        async with run_uvicorn(app) as running:
            async with mcp_client(
                f"{running.base_url}/mcp",
                PRIMARY_TOKEN,
                headers={
                    "Host": "mcp.example.org",
                    "Origin": "https://mcp.example.org",
                },
            ) as client:
                listed = await client.list_tools()
            self.assertTrue(listed.tools)

            async with httpx2.AsyncClient(
                headers={"Authorization": f"Bearer {PRIMARY_TOKEN}"}
            ) as client:
                with self.assertLogs(
                    "mcp.server.transport_security", level="WARNING"
                ):
                    bad_host = await client.post(
                        f"{running.base_url}/mcp",
                        headers={"Host": superseded_host},
                        json={},
                    )
                    bad_origin = await client.post(
                        f"{running.base_url}/mcp",
                        headers={
                            "Origin": f"https://{superseded_host}"
                        },
                        json={},
                    )

            self.assertEqual(bad_host.status_code, 421)
            self.assertEqual(bad_origin.status_code, 403)
            await self.assert_server_healthy(running.base_url, PRIMARY_TOKEN)
            self.assertFalse(running.task.done())

    async def test_healthz_honors_real_uvicorn_trusted_proxy_chain(self) -> None:
        app = create_app(self.settings())

        async with run_uvicorn(app) as running:
            async with httpx2.AsyncClient() as client:
                direct = await client.get(f"{running.base_url}/healthz")
                trusted_loopback = await client.get(
                    f"{running.base_url}/healthz",
                    headers={"X-Forwarded-For": "127.0.0.1"},
                )
                external = await client.get(
                    f"{running.base_url}/healthz",
                    headers={"X-Forwarded-For": "203.0.113.8"},
                )
                appended_external = await client.get(
                    f"{running.base_url}/healthz",
                    headers={
                        "X-Forwarded-For": "203.0.113.8, 127.0.0.1"
                    },
                )
                forged_loopback_prefix = await client.get(
                    f"{running.base_url}/healthz",
                    headers={
                        "X-Forwarded-For": "127.0.0.1, 203.0.113.8"
                    },
                )

            self.assertEqual(direct.status_code, 200)
            self.assertEqual(direct.json(), {"status": "ok"})
            self.assertEqual(trusted_loopback.status_code, 200)
            self.assertEqual(external.status_code, 403)
            self.assertEqual(appended_external.status_code, 403)
            self.assertEqual(forged_loopback_prefix.status_code, 403)
            self.assertFalse(running.task.done())

    async def test_rejects_request_bodies_larger_than_one_mebibyte(self) -> None:
        app = create_app(self.settings())

        async with run_uvicorn(app) as running:
            async with httpx2.AsyncClient(
                headers={"Authorization": f"Bearer {PRIMARY_TOKEN}"}
            ) as client:
                response = await client.post(
                    f"{running.base_url}/mcp",
                    headers={"Content-Type": "application/json"},
                    content=b"x" * (1024 * 1024 + 1),
                )

            self.assertEqual(response.status_code, 413)
            await self.assert_server_healthy(running.base_url, PRIMARY_TOKEN)
            self.assertFalse(running.task.done())

    async def test_partial_socket_disconnect_does_not_stop_or_poison_server(
        self,
    ) -> None:
        app = create_app(self.settings())

        async with run_uvicorn(app) as running:
            port = int(running.base_url.rsplit(":", 1)[1])
            _reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(
                b"POST /mcp HTTP/1.1\r\n"
                + f"Host: 127.0.0.1:{port}\r\n".encode()
                + f"Authorization: Bearer {PRIMARY_TOKEN}\r\n".encode()
                + b"Content-Type: application/json\r\n"
                + b"Content-Length: 100\r\n\r\n"
                + b'{"jsonrpc":"2.0",'
            )
            await writer.drain()
            writer.close()
            await writer.wait_closed()

            await self.assert_server_healthy(running.base_url, PRIMARY_TOKEN)
            self.assertFalse(running.task.done())

    async def test_slow_read_does_not_block_fast_read_or_event_loop(self) -> None:
        started = threading.Event()
        release = threading.Event()

        class DelayedVault(Vault):
            def search_wiki(self, query: str):
                started.set()
                release.wait(timeout=1)
                return []

            def list_recent(self, limit: int = 10):
                return []

        settings = self.settings(SECOND_BRAIN_MCP_MAX_CONCURRENCY="2")
        app = create_app(settings, DelayedVault(settings.root))

        async with run_uvicorn(app) as running:
            try:
                async with mcp_client(
                    f"{running.base_url}/mcp", PRIMARY_TOKEN
                ) as client:
                    probe_started_at = time.monotonic()

                    async def observe_loop() -> float:
                        await asyncio.sleep(0.05)
                        return time.monotonic() - probe_started_at

                    observer = asyncio.create_task(observe_loop())
                    await asyncio.sleep(0)
                    slow = asyncio.create_task(
                        client.call_tool("search_wiki", {"query": "slow"})
                    )
                    for _ in range(100):
                        if started.is_set():
                            break
                        await asyncio.sleep(0.01)
                    self.assertTrue(started.is_set())

                    try:
                        loop_latency = await asyncio.wait_for(
                            observer, timeout=1.5
                        )
                        self.assertLess(loop_latency, 0.25)
                        fast_started_at = time.monotonic()
                        fast = await asyncio.wait_for(
                            client.call_tool("list_recent", {}), timeout=0.5
                        )
                        self.assertLess(
                            time.monotonic() - fast_started_at, 0.5
                        )
                        self.assertFalse(fast.is_error, fast.content)
                    finally:
                        release.set()
                        await asyncio.gather(
                            observer, slow, return_exceptions=True
                        )
            finally:
                release.set()

            await self.assert_server_responsive(
                running.base_url, PRIMARY_TOKEN
            )
            self.assertFalse(running.task.done())

    async def test_uvicorn_helper_drains_after_repeated_cleanup_cancellation(
        self,
    ) -> None:
        entered = asyncio.Event()
        shutdown_started = asyncio.Event()
        finish_shutdown = asyncio.Event()
        captured_listeners = []
        running_server = []

        async def slow_shutdown(server, *, sockets):
            captured_listeners.extend(sockets)
            server.started = True
            while not server.should_exit:
                await asyncio.sleep(0.001)
            shutdown_started.set()
            await finish_shutdown.wait()

        async def consume_server() -> None:
            async with run_uvicorn(Starlette()) as running:
                running_server.append(running)
                entered.set()
                await asyncio.Future()

        with patch(
            "tests.native_mcp_test_support.uvicorn.Server.serve",
            new=slow_shutdown,
        ):
            consumer = asyncio.create_task(consume_server())
            await asyncio.wait_for(entered.wait(), timeout=1)
            consumer.cancel()
            await asyncio.wait_for(shutdown_started.wait(), timeout=1)
            consumer.cancel()
            await asyncio.sleep(0)
            finish_shutdown.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(consumer, timeout=1)

        await asyncio.sleep(0)
        self.assertTrue(running_server[0].task.done())
        self.assertEqual(captured_listeners[0].fileno(), -1)

    async def test_uvicorn_helper_closes_socket_when_server_task_fails(
        self,
    ) -> None:
        fail_server = asyncio.Event()
        captured_listeners = []
        running_server = []

        async def failing_server(server, *, sockets):
            captured_listeners.extend(sockets)
            server.started = True
            await fail_server.wait()
            raise RuntimeError("server task failed")

        with (
            patch(
                "tests.native_mcp_test_support.uvicorn.Server.serve",
                new=failing_server,
            ),
            self.assertRaisesRegex(RuntimeError, "server task failed"),
        ):
            async with run_uvicorn(Starlette()) as running:
                running_server.append(running)
                fail_server.set()
                while not running.task.done():
                    await asyncio.sleep(0)

        self.assertTrue(running_server[0].task.done())
        self.assertEqual(captured_listeners[0].fileno(), -1)

    async def test_cancelled_write_is_not_replayed(self) -> None:
        started = threading.Event()
        release = threading.Event()
        count_lock = threading.Lock()
        invocation_count = 0

        class CountingVault(Vault):
            def save_memory(self, title: str, content: str, **_kwargs):
                nonlocal invocation_count
                with count_lock:
                    invocation_count += 1
                started.set()
                release.wait(timeout=2)
                return {"path": "wiki/count.md", "commit": "test"}

        settings = self.settings(SECOND_BRAIN_MCP_ENABLE_WRITE="1")
        app = create_app(
            settings,
            CountingVault(settings.root, write_enabled=True),
        )

        async with run_uvicorn(app) as running:
            try:
                async with mcp_client(
                    f"{running.base_url}/mcp", PRIMARY_TOKEN
                ) as client:
                    write = asyncio.create_task(
                        client.call_tool(
                            "save_memory",
                            {"title": "Count once", "content": "Body"},
                        )
                    )
                    for _ in range(100):
                        if started.is_set():
                            break
                        await asyncio.sleep(0.01)
                    self.assertTrue(started.is_set())
                    write.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await write
            finally:
                release.set()

            await asyncio.sleep(0.05)
            self.assertEqual(invocation_count, 1)
            await self.assert_server_responsive(
                running.base_url, PRIMARY_TOKEN
            )
            self.assertFalse(running.task.done())

    async def test_main_runs_hardened_single_worker_uvicorn(self) -> None:
        settings = self.settings()

        with (
            patch.object(
                NativeServerSettings,
                "from_env",
                return_value=settings,
            ),
            patch("second_brain_mcp.native_server.uvicorn.run") as run,
        ):
            result = main()

        self.assertEqual(result, 0)
        app = run.call_args.args[0]
        self.assertIsInstance(app, Starlette)
        self.assertEqual(
            run.call_args.kwargs,
            {
                "host": "127.0.0.1",
                "port": 8765,
                "workers": 1,
                "access_log": False,
                "proxy_headers": False,
                "forwarded_allow_ips": "127.0.0.1",
                "timeout_graceful_shutdown": 300,
            },
        )


if __name__ == "__main__":
    unittest.main()
