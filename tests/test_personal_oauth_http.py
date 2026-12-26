"""Exercise the real SDK OAuth handlers and the personal linking page."""

import base64
import hashlib
from pathlib import Path
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

import httpx2 as httpx

from second_brain_mcp.native_server import NativeServerSettings, create_app


RESOURCE = "https://mcp.example.org/mcp"
CALLBACK = "https://chatgpt.com/connector/oauth/test_callback"
CLAUDE = "https://claude.ai/api/mcp/auth_callback"


class PersonalOAuthHttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        settings = NativeServerSettings.from_env({
            "SECOND_BRAIN_ROOT": self.temp.name,
            "SECOND_BRAIN_MCP_PUBLIC_URL": "https://mcp.example.org",
            "SECOND_BRAIN_MCP_HTTP_TOKEN": "legacy-test-bearer" * 3,
            "SECOND_BRAIN_MCP_OAUTH_STATE_PATH": str(Path(self.temp.name) / "private" / "oauth.sqlite3"),
        })
        self.app = create_app(settings)
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="https://mcp.example.org")
        self.addAsyncCleanup(self.http.aclose)

    async def register(self, callbacks, method):
        return await self.http.post("/register", json={
            "redirect_uris": callbacks, "scope": "mcp",
            "token_endpoint_auth_method": method,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        })

    async def test_metadata_and_unauthenticated_challenge(self):
        response = await self.http.get("/.well-known/oauth-authorization-server")
        self.assertEqual(response.status_code, 200)
        metadata = response.json()
        self.assertEqual(metadata["code_challenge_methods_supported"], ["S256"])
        for endpoint in ("token", "revocation"):
            self.assertEqual(metadata[f"{endpoint}_endpoint_auth_methods_supported"], ["client_secret_post", "none"])
        self.assertEqual(metadata["registration_endpoint"], "https://mcp.example.org/register")
        response = await self.http.get("/.well-known/oauth-protected-resource/mcp")
        resource_metadata = response.json()
        self.assertEqual(resource_metadata["resource"], RESOURCE)
        self.assertEqual(resource_metadata["scopes_supported"], ["mcp"])
        self.assertEqual(resource_metadata["authorization_servers"], [metadata["issuer"]])
        response = await self.http.post("/mcp", json={})
        self.assertEqual(response.status_code, 401)
        self.assertIn("resource_metadata=", response.headers["www-authenticate"])

    async def test_chatgpt_link_refresh_and_revocation(self):
        await self.check_link(CALLBACK, "client_secret_post")

    async def test_claude_public_link_refresh_and_revocation(self):
        await self.check_link(CLAUDE, "none")

    async def test_claude_confidential_link_refresh_and_revocation(self):
        await self.check_link(CLAUDE, "client_secret_post")

    async def check_link(self, callback, method):
        provider = self.app.state.personal_oauth
        self.assertEqual((await self.register([callback], method)).status_code, 400)
        provider.open_enrollment()
        registration = await self.register([callback], method)
        self.assertEqual(registration.status_code, 201, registration.text)
        client = registration.json()
        credentials = {"client_id": client["client_id"]}
        if method == "none":
            self.assertNotIn("client_secret", client)
        else:
            credentials["client_secret"] = client["client_secret"]
        verifier = "v" * 43
        code = await self.approve_one_request(callback, client["client_id"], verifier)
        data = dict(grant_type="authorization_code", **credentials, code=code,
                    code_verifier=verifier, redirect_uri=callback, resource=RESOURCE)
        if method == "client_secret_post":
            missing = {key: value for key, value in data.items() if key != "client_secret"}
            self.assertEqual((await self.http.post("/token", data=missing)).status_code, 401)
        wrong = await self.http.post("/token", data={**data, "resource": "https://other.test"})
        self.assertEqual(wrong.status_code, 400)
        wrong = await self.http.post("/token", data={**data, "code_verifier": "wrong"})
        self.assertEqual(wrong.status_code, 400)
        response = await self.http.post("/token", data=data)
        self.assertEqual(response.status_code, 200, response.text)
        tokens = response.json()
        self.assertEqual((await self.http.post("/token", data=data)).status_code, 400)
        access = await provider.load_access_token(tokens["access_token"])
        self.assertEqual(access.subject, "owner")
        await self.check_refresh_and_revoke(credentials, tokens)

    async def approve_one_request(self, callback, client_id, verifier):
        provider = self.app.state.personal_oauth
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        params = {
            "client_id": client_id, "redirect_uri": callback,
            "response_type": "code", "scope": "mcp", "state": "csrf-state",
            "code_challenge": challenge, "code_challenge_method": "S256", "resource": RESOURCE,
        }
        response = await self.http.get("/authorize", params=params)
        self.assertEqual(response.status_code, 302, response.text)
        pair_url = response.headers["location"]
        page = await self.http.get(pair_url)
        self.assertEqual(page.status_code, 200)
        self.assertIn("Waiting for approval", page.text)
        self.assertIn(urlsplit(callback).hostname, page.text)
        browser_token = urlsplit(pair_url).path.rsplit("/", 1)[-1]
        request_id = provider.pending(browser_token)["id"]
        self.assertIn(request_id, page.text)
        other = await self.http.get("/authorize", params={**params, "state": "other"})
        other_url = other.headers["location"]
        self.assertEqual((await self.http.get(other_url)).status_code, 200)
        provider.approve(request_id)
        self.assertEqual((await self.http.get(other_url)).status_code, 410)
        denied = await self.http.get("/authorize", params=params)
        self.assertEqual(parse_qs(urlsplit(denied.headers["location"]).query)["error"], ["access_denied"])
        response = await self.http.get(pair_url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["location"].split("?")[0], callback)
        query = parse_qs(urlsplit(response.headers["location"]).query)
        self.assertEqual(query["state"], ["csrf-state"])
        metadata = (await self.http.get("/.well-known/oauth-authorization-server")).json()
        self.assertEqual(query["iss"], [metadata["issuer"]])
        return query["code"][0]

    async def check_refresh_and_revoke(self, credentials, tokens):
        provider = self.app.state.personal_oauth
        response = await self.http.post("/token", data={
            "grant_type": "refresh_token", **credentials, "refresh_token": tokens["refresh_token"],
            "resource": RESOURCE,
        })
        self.assertEqual(response.status_code, 200, response.text)
        rotated = response.json()
        self.assertNotEqual(rotated["refresh_token"], tokens["refresh_token"])
        self.assertIsNone(await provider.load_access_token(tokens["access_token"]))
        if "client_secret" in credentials:
            missing = await self.http.post("/revoke", data={
                "client_id": credentials["client_id"], "token": rotated["refresh_token"],
            })
            self.assertEqual(missing.status_code, 401)
        self.assertIsNotNone(await provider.load_access_token(rotated["access_token"]))
        response = await self.http.post("/revoke", data={
            **credentials, "token": rotated["refresh_token"], "token_type_hint": "refresh_token",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(await provider.load_access_token(rotated["access_token"]))

    async def test_second_claude_registration_cannot_use_the_first_grant(self):
        self.app.state.personal_oauth.open_enrollment()
        first = (await self.register([CLAUDE], "none")).json()["client_id"]
        second = (await self.register([CLAUDE], "none")).json()["client_id"]
        self.assertNotEqual(first, second)
        verifier = "v" * 43
        code = await self.approve_one_request(CLAUDE, first, verifier)
        exchange = dict(grant_type="authorization_code", code=code, code_verifier=verifier,
                        redirect_uri=CLAUDE, resource=RESOURCE)
        denied = await self.http.post("/token", data={**exchange, "client_id": second})
        self.assertEqual(denied.json()["error"], "invalid_grant")
        tokens = (await self.http.post("/token", data={**exchange, "client_id": first})).json()
        denied = await self.http.post("/token", data={
            "grant_type": "refresh_token", "client_id": second, "resource": RESOURCE,
            "refresh_token": tokens["refresh_token"],
        })
        self.assertEqual(denied.json()["error"], "invalid_grant")
        await self.check_refresh_and_revoke({"client_id": first}, tokens)

    async def test_revocation_keeps_sdk_body_limit(self):
        response = await self.http.post("/revoke", content=b"x" * (4 * 1024 * 1024 + 1))
        self.assertEqual(response.status_code, 413)

    async def test_only_the_hosted_claude_callback_can_register_without_a_secret(self):
        self.app.state.personal_oauth.open_enrollment()
        for callbacks in ([CALLBACK], [CALLBACK, CLAUDE], [CLAUDE, CALLBACK]):
            with self.subTest(callbacks=callbacks):
                self.assertEqual((await self.register(callbacks, "none")).status_code, 400)

    async def test_rejects_unknown_or_mixed_callbacks_while_enrollment_is_open(self):
        self.app.state.personal_oauth.open_enrollment()
        for callbacks in (
            ["https://evil.test/"], [CLAUDE, CALLBACK], [CLAUDE, "https://evil.test/"],
            [CLAUDE + "/"], [CLAUDE + "?x=1"], [CLAUDE + "#fragment"],
            [CLAUDE.replace("https:", "http:")], [CLAUDE.replace("claude.ai", "claude.ai.example.org")],
            ["http://localhost:3000/callback"],
        ):
            with self.subTest(callbacks=callbacks):
                response = await self.register(callbacks, "client_secret_post")
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["error"], "invalid_redirect_uri")

    async def test_rejects_public_approval(self):
        self.assertEqual((await self.http.post("/oauth/approve", json={"id": "anything"})).status_code, 404)
        self.assertEqual((await self.http.get("/oauth/pair/invalid")).status_code, 410)

    async def test_static_bearer_remains_accepted(self):
        access = await self.app.state.personal_oauth.load_access_token("legacy-test-bearer" * 3)
        self.assertEqual(access.client_id, "second-brain-personal")
