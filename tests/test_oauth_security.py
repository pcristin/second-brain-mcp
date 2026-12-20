"""Personal enrollment and request-admission security regressions."""

import asyncio
import json
from pathlib import Path
import tempfile
import time
import unittest
from urllib.parse import parse_qs, urlsplit

import httpx2 as httpx
from mcp.server.auth.provider import AuthorizationParams, AuthorizeError
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from second_brain_mcp.native_server import NativeServerSettings, create_app
from second_brain_mcp.personal_oauth import PersonalOAuthProvider
from tests.native_mcp_test_support import _drain_sse_watcher


CALLBACK = "https://chatgpt.com/connector/oauth/security_test"


class OAuthSecurityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = create_app(NativeServerSettings.from_env({
            "SECOND_BRAIN_ROOT": self.temp.name,
            "SECOND_BRAIN_MCP_PUBLIC_URL": "https://mcp.example.org",
            "SECOND_BRAIN_MCP_HTTP_TOKEN": "legacy-test-token" * 3,
            "SECOND_BRAIN_MCP_OAUTH_STATE_PATH": str(Path(self.temp.name) / "private" / "state.sqlite3"),
        }))
        self.provider = self.app.state.personal_oauth
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="https://mcp.example.org")
        self.addAsyncCleanup(self.http.aclose)

    async def asyncTearDown(self):
        await _drain_sse_watcher()

    async def test_fresh_server_rejects_public_registration(self):
        response = await self.http.post("/register", json={
            "redirect_uris": [CALLBACK], "scope": "mcp",
            "token_endpoint_auth_method": "client_secret_post",
        })
        self.assertEqual(response.status_code, 400)

    async def issue_access(self):
        self.provider.open_enrollment()
        client = OAuthClientInformationFull(
            client_id="security-test", client_secret="fixture-secret",
            redirect_uris=[AnyUrl(CALLBACK)], scope="mcp",
            token_endpoint_auth_method="client_secret_post",
        )
        await self.provider.register_client(client)
        url = await self.provider.authorize(client, AuthorizationParams(
            state="fixture", scopes=["mcp"], code_challenge="a" * 43,
            redirect_uri=AnyUrl(CALLBACK), redirect_uri_provided_explicitly=True,
            resource="https://mcp.example.org/mcp",
        ))
        browser_token = urlsplit(url).path.rsplit("/", 1)[-1]
        self.provider.approve(self.provider.pending(browser_token)["id"])
        code = parse_qs(urlsplit(self.provider.complete(browser_token)).query)["code"][0]
        return await self.provider.exchange_authorization_code(
            client, await self.provider.load_authorization_code(client, code))

    async def delayed_initialize(self, change_grant, *, declared_length, private_read=False):
        tokens = await self.issue_access()
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "security-fixture", "version": "1"},
        }}).encode()
        waiting = asyncio.Event()
        finish = asyncio.Event()

        async def upload():
            yield body[:1]
            waiting.set()
            await finish.wait()
            yield body[1:]

        headers = {"Authorization": "Bearer " + tokens.access_token,
                   "Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if declared_length:
            headers["Content-Length"] = str(len(body))
        async with self.app.router.lifespan_context(self.app):
            if private_read:
                initialized = await asyncio.wait_for(self.http.post("/mcp", headers=headers, content=body), 3)
                headers["mcp-session-id"] = initialized.headers["mcp-session-id"]
                headers["mcp-protocol-version"] = "2025-11-25"
                headers.pop("Content-Length", None)
                await asyncio.wait_for(self.http.post("/mcp", headers=headers, json={
                    "jsonrpc": "2.0", "method": "notifications/initialized",
                }), 3)
                fixture = Path(self.temp.name) / "wiki" / "private-fixture.md"
                fixture.parent.mkdir(exist_ok=True)
                fixture.write_text("Private fixture evidence for security tests.\n", encoding="utf-8")
                body = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                    "name": "read_page", "arguments": {"path": "wiki/private-fixture.md"},
                }}).encode()
                control = await asyncio.wait_for(self.http.post("/mcp", headers=headers, content=body), 3)
                self.assertEqual(control.status_code, 200)
                self.assertIn("Private fixture evidence", control.text)
                if declared_length:
                    headers["Content-Length"] = str(len(body))
            request = asyncio.create_task(self.http.post("/mcp", headers=headers, content=upload()))
            try:
                await asyncio.wait_for(waiting.wait(), timeout=2)
                access = await self.provider.load_access_token(tokens.access_token)
                if change_grant == "revoke":
                    await self.provider.revoke_token(access)
                else:
                    with self.provider.store.transaction() as db:
                        db.execute("UPDATE records SET expires=? WHERE kind='access'", (time.time() - 1,))
                finish.set()
                response = await asyncio.wait_for(request, timeout=3)
            finally:
                finish.set()
                if not request.done():
                    request.cancel()
                await asyncio.gather(request, return_exceptions=True)
        self.assertEqual(response.status_code, 401, response.text)
        self.assertNotIn("mcp-session-id", response.headers)

    async def test_incomplete_upload_rejects_token_revoked_before_body_completion(self):
        await self.delayed_initialize("revoke", declared_length=True)

    async def test_chunked_upload_rejects_token_revoked_before_body_completion(self):
        await self.delayed_initialize("revoke", declared_length=False)

    async def test_incomplete_upload_rejects_token_expired_before_body_completion(self):
        await self.delayed_initialize("expire", declared_length=False)

    async def test_established_session_private_read_rejected_after_revocation(self):
        await self.delayed_initialize("revoke", declared_length=True, private_read=True)

    async def test_established_session_chunked_private_read_rejected_after_expiry(self):
        await self.delayed_initialize("expire", declared_length=False, private_read=True)

    async def test_approved_link_closes_enrollment_but_keeps_refresh_working(self):
        tokens = await self.issue_access()
        response = await self.http.post("/register", json={"redirect_uris": [CALLBACK]})
        self.assertEqual(response.status_code, 400)
        client = await self.provider.get_client("security-test")
        with self.assertRaises(AuthorizeError):
            await self.provider.authorize(client, AuthorizationParams(
                state="another", scopes=["mcp"], code_challenge="b" * 43,
                redirect_uri=AnyUrl(CALLBACK), redirect_uri_provided_explicitly=True,
                resource="https://mcp.example.org/mcp",
            ))
        response = await self.http.post("/token", data={
            "grant_type": "refresh_token", "client_id": "security-test",
            "client_secret": "fixture-secret", "refresh_token": tokens.refresh_token,
            "resource": "https://mcp.example.org/mcp",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(await self.provider.load_access_token(response.json()["access_token"]))

    async def test_legacy_state_migrates_closed_without_invalidating_grants(self):
        tokens = await self.issue_access()
        with self.provider.store.transaction() as db:
            db.execute("DROP TABLE enrollment")
        migrated = PersonalOAuthProvider(self.provider.store.path, "https://mcp.example.org/mcp")
        self.assertIsNotNone(await migrated.load_access_token(tokens.access_token))
        client = await migrated.get_client("security-test")
        refresh = await migrated.load_refresh_token(client, tokens.refresh_token)
        rotated = await migrated.exchange_refresh_token(client, refresh, ["mcp"])
        self.assertIsNotNone(await migrated.load_access_token(rotated.access_token))
        with migrated.store.transaction() as db:
            self.assertEqual(db.execute("SELECT open_until FROM enrollment").fetchone()[0], 0)

    async def test_spent_refresh_revocation_and_exchange_have_distinct_local_events(self):
        for path, expected in (("/revoke", "client_revoked_spent"), ("/token", "refresh_reuse")):
            with self.subTest(path=path):
                tokens = await self.issue_access()
                form = {"grant_type": "refresh_token", "client_id": "security-test",
                        "client_secret": "fixture-secret", "refresh_token": tokens.refresh_token,
                        "resource": "https://mcp.example.org/mcp"}
                rotated = (await self.http.post("/token", data=form)).json()
                if path == "/revoke":
                    form["token"] = tokens.refresh_token
                    form["token_type_hint"] = "refresh_token"
                response = await self.http.post(path, data=form)
                self.assertEqual(response.status_code, 200 if path == "/revoke" else 400)
                self.assertIsNone(await self.provider.load_access_token(rotated["access_token"]))
                self.assertEqual(self.provider.store.status()["events"][-1]["event"], expected)
        self.assertEqual((await self.http.get("/oauth/status")).status_code, 404)

    async def test_local_window_expires_and_survives_restart(self):
        self.provider.open_enrollment()
        restarted = PersonalOAuthProvider(self.provider.store.path, "https://mcp.example.org/mcp")
        with restarted.store.transaction() as db:
            db.execute("UPDATE enrollment SET open_until=?", (time.time() - 1,))
        response = await self.http.post("/register", json={"redirect_uris": [CALLBACK]})
        self.assertEqual(response.status_code, 400)
        self.provider.open_enrollment()
        response = await self.http.post("/register", json={"redirect_uris": [CALLBACK]})
        self.assertEqual(response.status_code, 201)
        self.provider.close_enrollment()
        response = await self.http.post("/register", json={"redirect_uris": [CALLBACK]})
        self.assertEqual(response.status_code, 400)

    async def test_size_limits_and_anonymous_challenge_remain_enforced(self):
        response = await self.http.post("/mcp", json={})
        self.assertEqual(response.status_code, 401)
        self.assertIn("resource_metadata=", response.headers["www-authenticate"])

        async def oversized():
            yield b"x" * (1024 * 1024)
            yield b"x"

        response = await self.http.post("/mcp", content=oversized(),
                                        headers={"Authorization": "Bearer " + "legacy-test-token" * 3})
        self.assertEqual(response.status_code, 413)

    async def test_invalid_bearer_rejected_without_reading_upload(self):
        consumed = []

        async def upload():
            consumed.append(True)
            yield b"{}"

        response = await self.http.post("/mcp", content=upload(),
                                        headers={"Authorization": "Bearer invalid-fixture-token"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(consumed, [])
