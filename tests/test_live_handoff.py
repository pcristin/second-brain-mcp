"""Read a committed decision across two open MCP transports, then swap roles."""

from contextlib import asynccontextmanager
import hashlib
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import httpx2
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from scripts import setup_agent
from second_brain_mcp.native_server import NativeServerSettings, create_app
from tests.native_mcp_test_support import mcp_client, run_uvicorn


# Run the real launcher with an audit hook scoped to the stdio child. Record
# attempts even if a provider client catches the exception or retries.
OFFLINE_STDIO = """
import pathlib, runpy, sys
def guard(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        pathlib.Path("outbound").touch()
        raise AssertionError("unexpected network access from stdio")
sys.addaudithook(guard)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class LiveHandoffTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.home), "PATH": os.environ["PATH"],
        }, clear=True))
        self.root = setup_agent.initialize(self.home / "vault")
        self.token = secrets.token_hex(32)
        self.allowed = None
        def check(address):
            if not self.allowed or address != self.allowed:
                (self.home / "outbound").touch()
                raise AssertionError("unexpected network access from HTTP")

        def local_only(method):
            def guarded(sock, address):
                check(address)
                return method(sock, address)
            return guarded

        resolve = socket.getaddrinfo

        def lookup(host, port, *args, **kwargs):
            check((host, port))
            return resolve(host, port, *args, **kwargs)

        self.enterContext(patch.object(socket, "getaddrinfo", lookup))
        for method in ("connect", "connect_ex"):
            self.enterContext(patch.object(
                socket.socket, method, local_only(getattr(socket.socket, method)),
            ))
        self.addCleanup(self.assert_no_outbound)

    def assert_no_outbound(self):
        self.assertFalse((self.home / "outbound").exists())

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root)

    def resolve(self, revision):
        self.assertRegex(revision, r"^[0-9a-f]{4,64}$")
        return self.git("rev-parse", "--verify", f"{revision}^{{commit}}")

    @asynccontextmanager
    async def sessions(self, *, http_writes):
        settings = NativeServerSettings.from_env({
            "SECOND_BRAIN_ROOT": str(self.root),
            "SECOND_BRAIN_MCP_HTTP_TOKEN": self.token,
            "SECOND_BRAIN_MCP_ENABLE_WRITE": "1" if http_writes else "0",
        })
        self.assertFalse(settings.openai_enabled)
        python, isolated, *command = setup_agent.command(self.root, write=not http_writes)
        stdio = StdioServerParameters(
            command=python, args=[isolated, "-c", OFFLINE_STDIO, *command], cwd=self.home,
        )
        async with run_uvicorn(create_app(settings)) as running:
            url = running.base_url + "/mcp"
            self.allowed = ("127.0.0.1", httpx2.URL(url).port)
            async with httpx2.AsyncClient(trust_env=False) as anonymous:
                self.assertEqual((await anonymous.post(url, json={})).status_code, 401)
            async with (
                mcp_client(url, self.token) as http,
                Client(stdio, mode="legacy", read_timeout_seconds=20) as pipe,
            ):
                writer, reader = (http, pipe) if http_writes else (pipe, http)
                available = {t.name for t in (await writer.list_tools()).tools}
                self.assertTrue({"save_memory", "update_memory"} <= available)
                tools = (await reader.list_tools()).tools
                names = {t.name for t in tools}
                self.assertTrue({"read_page", "recall_context"} <= names)
                self.assertFalse({"save_memory", "update_memory"} & names)
                for tool in tools:
                    self.assertIs(tool.annotations.read_only_hint, True, tool.name)
                denied = await reader.call_tool("save_memory", {
                    "title": "Forbidden", "content": "This must never be saved.",
                })
                self.assertTrue(denied.is_error)
                self.assertIn("--enable-write", denied.content[0].text)
                yield writer, reader

    async def call(self, client, name, **arguments):
        reply = await client.call_tool(name, arguments)
        self.assertFalse(reply.is_error, reply.content)
        self.assertIsInstance(reply.structured_content, dict)
        return reply.structured_content

    async def recall(self, reader):
        result = await self.call(
            reader, "recall_context", mode="fast", query=setup_agent.TITLE,
        )
        return {item["path"] for item in result["recommended_context"]}

    async def check_commit(self, reader, path, revision, parent, text):
        self.assertEqual(self.git("rev-parse", "HEAD"), self.resolve(revision))
        self.assertEqual(self.git("rev-parse", "HEAD^"), self.resolve(parent))
        raw = self.git("show", f"HEAD:{path}")
        digest = hashlib.sha256(raw).hexdigest()
        page = await self.call(reader, "read_page", path=path, expected_content_sha256=digest)
        self.assertEqual(page["content_sha256"], digest)
        self.assertEqual(page["content"], raw.decode())
        self.assertIn(text, page["content"])
        return digest

    async def exercise(self, *, http_first):
        initial = self.git("rev-parse", "HEAD").decode().strip()
        async with self.sessions(http_writes=http_first) as (writer, reader):
            before = await self.recall(reader)
            saved = await self.call(
                writer, "save_memory", title=setup_agent.TITLE, content=setup_agent.DECISION,
                page_type="decision", scope="garden", valid_from="2025-01-01",
            )
            self.assertIs(saved["commit"]["committed"], True)
            path, first = saved["path"], saved["commit"]["rev"]
            self.assertNotIn(path, before)
            self.assertIn(path, await self.recall(reader))
            digest = await self.check_commit(reader, path, first, initial, setup_agent.DECISION)

        # Permissions belong to the server process. Start a second pair with
        # opposite permissions and warm the reader before the update.
        async with self.sessions(http_writes=not http_first) as (writer, reader):
            old = await self.call(reader, "read_page", path=path)
            self.assertEqual(old["content_sha256"], digest)
            replacement = "Use round markers with raised dots for moonflowers."
            update = await self.call(
                writer, "update_memory", operation_id="garden-revision",
                previous_paths=[path], expected_hashes={path: digest},
                title="Moon garden markers revised", content=replacement,
                reason="The raised dots are easier to feel.", scope="garden",
                effective_at="2025-02-01",
            )
            self.assertEqual(update["outcome"], "applied")
            stale = await reader.call_tool("read_page", {
                "path": path, "expected_content_sha256": digest,
            })
            self.assertTrue(stale.is_error)
            self.assertIsNone(stale.structured_content)
            self.assertEqual([c.text for c in stale.content], ["source_changed"])
            await self.check_commit(reader, update["path"], update["commit"], first, replacement)
            current = await self.call(reader, "read_page", path=path)
            self.assertNotEqual(current["content_sha256"], digest)
            self.assertIn(update["path"], current["content"])

    async def test_http_writes_then_stdio_updates(self):
        await self.exercise(http_first=True)

    async def test_stdio_writes_then_http_updates(self):
        await self.exercise(http_first=False)
