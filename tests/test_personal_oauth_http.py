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

    async def register(self):
        self.app.state.personal_oauth.open_enrollment()
        response = await self.http.post("/register", json={
            "redirect_uris": [CALLBACK], "scope": "mcp",
            "token_endpoint_auth_method": "client_secret_post",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    async def test_metadata_and_unauthenticated_challenge(self):
        response = await self.http.get("/.well-known/oauth-authorization-server")
        self.assertEqual(response.status_code, 200)
        metadata = response.json()
        self.assertEqual(metadata["code_challenge_methods_supported"], ["S256"])
        self.assertEqual(metadata["token_endpoint_auth_methods_supported"], ["client_secret_post"])
        self.assertEqual(metadata["registration_endpoint"], "https://mcp.example.org/register")
        response = await self.http.get("/.well-known/oauth-protected-resource/mcp")
        resource_metadata = response.json()
        self.assertEqual(resource_metadata["resource"], RESOURCE)
        self.assertEqual(resource_metadata["authorization_servers"], [metadata["issuer"]])
        response = await self.http.post("/mcp", json={})
        self.assertEqual(response.status_code, 401)
        self.assertIn("resource_metadata=", response.headers["www-authenticate"])

    async def test_full_link_pkce_resource_binding_refresh_and_revocation(self):
        client = await self.register()
        verifier = "v" * 43
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        response = await self.http.get("/authorize", params={
            "client_id": client["client_id"], "redirect_uri": CALLBACK,
            "response_type": "code", "scope": "mcp", "state": "csrf-state",
            "code_challenge": challenge, "code_challenge_method": "S256", "resource": RESOURCE,
        })
        self.assertEqual(response.status_code, 302, response.text)
        pair_url = response.headers["location"]
        page = await self.http.get(pair_url)
        self.assertEqual(page.status_code, 200)
        self.assertIn("Waiting for approval", page.text)
        browser_token = urlsplit(pair_url).path.rsplit("/", 1)[-1]
        provider = self.app.state.personal_oauth
        provider.approve(provider.pending(browser_token)["id"])
        response = await self.http.get(pair_url)
        self.assertEqual(response.status_code, 302)
        query = parse_qs(urlsplit(response.headers["location"]).query)
        self.assertEqual(query["state"], ["csrf-state"])
        metadata = (await self.http.get("/.well-known/oauth-authorization-server")).json()
        self.assertEqual(query["iss"], [metadata["issuer"]])
        data = dict(grant_type="authorization_code", client_id=client["client_id"],
                    client_secret=client["client_secret"], code=query["code"][0],
                    code_verifier=verifier, redirect_uri=CALLBACK, resource=RESOURCE)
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
        response = await self.http.post("/token", data={
            "grant_type": "refresh_token", "client_id": client["client_id"],
            "client_secret": client["client_secret"], "refresh_token": tokens["refresh_token"],
            "resource": RESOURCE,
        })
        self.assertEqual(response.status_code, 200, response.text)
        rotated = response.json()
        response = await self.http.post("/revoke", data={
            "client_id": client["client_id"], "client_secret": client["client_secret"],
            "token": rotated["refresh_token"], "token_type_hint": "refresh_token",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(await provider.load_access_token(rotated["access_token"]))

    async def test_rejects_non_chatgpt_registration_and_public_approval(self):
        response = await self.http.post("/register", json={"redirect_uris": ["https://evil.test/"]})
        self.assertEqual(response.status_code, 400)
        self.assertEqual((await self.http.post("/oauth/approve", json={"id": "anything"})).status_code, 404)
        self.assertEqual((await self.http.get("/oauth/pair/invalid")).status_code, 410)

    async def test_static_bearer_remains_accepted(self):
        access = await self.app.state.personal_oauth.load_access_token("legacy-test-bearer" * 3)
        self.assertEqual(access.client_id, "second-brain-personal")
