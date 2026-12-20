"""Personal OAuth grant and credential boundaries."""

import base64
import hashlib
from pathlib import Path
import tempfile
import time
import unittest
from urllib.parse import parse_qs, urlsplit

from mcp.server.auth.provider import AuthorizationParams, AuthorizeError, TokenError
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from second_brain_mcp.personal_oauth import PersonalOAuthProvider


RESOURCE = "https://mcp.example.org/mcp"
CALLBACK = "https://chatgpt.com/connector/oauth/test_callback"


class PersonalOAuthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "private" / "oauth.sqlite3"
        self.provider = PersonalOAuthProvider(self.db, RESOURCE)
        self.provider.open_enrollment()
        self.client = OAuthClientInformationFull(
            client_id="chatgpt-test", client_secret="test-client-secret",
            redirect_uris=[AnyUrl(CALLBACK)], scope="mcp",
            token_endpoint_auth_method="client_secret_post",
            grant_types=["authorization_code", "refresh_token"],
        )
        await self.provider.register_client(self.client)
        self.verifier = "a" * 43
        self.challenge = base64.urlsafe_b64encode(
            hashlib.sha256(self.verifier.encode()).digest()
        ).decode().rstrip("=")

    def params(self, **changes):
        values = dict(state="test-state", scopes=["mcp"],
                      code_challenge=self.challenge, redirect_uri=AnyUrl(CALLBACK),
                      redirect_uri_provided_explicitly=True, resource=RESOURCE)
        values.update(changes)
        return AuthorizationParams(**values)

    async def approved_code(self):
        self.provider.open_enrollment()
        url = await self.provider.authorize(self.client, self.params())
        browser_token = urlsplit(url).path.rsplit("/", 1)[-1]
        pending = self.provider.pending(browser_token)
        self.assertEqual(pending["status"], "pending")
        self.assertIsNone(self.provider.complete(browser_token))
        self.provider.approve(pending["id"])
        redirect = self.provider.complete(browser_token)
        query = parse_qs(urlsplit(redirect).query)
        self.assertEqual(query["state"], ["test-state"])
        self.assertEqual(query["iss"], ["https://mcp.example.org/"])
        self.assertIsNone(self.provider.complete(browser_token))
        return await self.provider.load_authorization_code(self.client, query["code"][0])

    async def test_owner_approval_single_use_grant_and_persistent_tokens(self):
        code = await self.approved_code()
        tokens = await self.provider.exchange_authorization_code(self.client, code)
        with self.assertRaises(TokenError):
            await self.provider.exchange_authorization_code(self.client, code)
        restarted = PersonalOAuthProvider(self.db, RESOURCE)
        access = await restarted.load_access_token(tokens.access_token)
        self.assertEqual(access.subject, "owner")
        self.assertEqual(access.resource, RESOURCE)
        self.assertEqual(access.scopes, ["mcp"])
        self.assertIsNone(await restarted.load_access_token("wrong"))
        self.assertEqual(self.db.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.db.parent.stat().st_mode & 0o777, 0o700)
        data = self.db.read_bytes()
        self.assertNotIn(tokens.access_token.encode(), data)
        self.assertNotIn(tokens.refresh_token.encode(), data)

    async def test_refresh_rotation_and_family_revocation(self):
        tokens = await self.provider.exchange_authorization_code(
            self.client, await self.approved_code())
        refresh = await self.provider.load_refresh_token(self.client, tokens.refresh_token)
        rotated = await self.provider.exchange_refresh_token(self.client, refresh, ["mcp"])
        self.assertIsNone(await self.provider.load_access_token(tokens.access_token))
        token = await self.provider.load_access_token(rotated.access_token)
        await self.provider.revoke_token(token)
        self.assertIsNone(await self.provider.load_access_token(rotated.access_token))
        self.assertIsNone(await self.provider.load_refresh_token(self.client, rotated.refresh_token))

    async def test_spent_refresh_replay_revokes_replacement_family(self):
        for replay_via_load in (True, False):
            tokens = await self.provider.exchange_authorization_code(self.client, await self.approved_code())
            refresh = await self.provider.load_refresh_token(self.client, tokens.refresh_token)
            rotated = await self.provider.exchange_refresh_token(self.client, refresh, ["mcp"])
            self.assertIsNotNone(await self.provider.load_access_token(rotated.access_token))
            if replay_via_load:
                self.assertIsNone(await self.provider.load_refresh_token(self.client, tokens.refresh_token))
            else:
                with self.assertRaises(TokenError):
                    await self.provider.exchange_refresh_token(self.client, refresh, ["mcp"])
            self.assertIsNone(await self.provider.load_access_token(rotated.access_token))
            self.assertIsNone(await self.provider.load_refresh_token(self.client, rotated.refresh_token))

    async def test_rejects_wrong_resource_scopes_client_and_redirect(self):
        for change in ({"resource": "https://other.test/mcp"}, {"resource": None},
                       {"scopes": ["admin"]}, {"redirect_uri": AnyUrl("https://evil.test/")}):
            with self.subTest(change=change), self.assertRaises(AuthorizeError):
                await self.provider.authorize(self.client, self.params(**change))
        code = await self.approved_code()
        other = self.client.model_copy(update={"client_id": "other"})
        with self.assertRaises(TokenError):
            await self.provider.exchange_authorization_code(other, code)
        tokens = await self.provider.exchange_authorization_code(self.client, code)
        self.assertIsNone(await self.provider.load_refresh_token(other, tokens.refresh_token))

    async def test_expired_requests_codes_and_credentials_fail_closed(self):
        url = await self.provider.authorize(self.client, self.params())
        browser_token = urlsplit(url).path.rsplit("/", 1)[-1]
        pending = self.provider.pending(browser_token)
        with self.provider.store.transaction() as db:
            db.execute("UPDATE records SET expires=? WHERE kind='pending'", (time.time() - 1,))
        with self.assertRaises(ValueError):
            self.provider.approve(pending["id"])
        self.assertIsNone(self.provider.complete(browser_token))
        code = await self.approved_code()
        with self.provider.store.transaction() as db:
            db.execute("UPDATE records SET expires=? WHERE kind='code'", (time.time() - 1,))
        with self.assertRaises(TokenError):
            await self.provider.exchange_authorization_code(self.client, code)
        tokens = await self.provider.exchange_authorization_code(self.client, await self.approved_code())
        with self.provider.store.transaction() as db:
            db.execute("UPDATE records SET expires=? WHERE kind IN ('access','refresh')", (time.time() - 1,))
        self.assertIsNone(await self.provider.load_access_token(tokens.access_token))
        self.assertIsNone(await self.provider.load_refresh_token(self.client, tokens.refresh_token))


if __name__ == "__main__":
    unittest.main()
