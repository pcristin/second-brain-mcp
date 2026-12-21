"""Verify OAuth principals over the official MCP client transport."""

from pathlib import Path
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

from mcp.server.auth.provider import AuthorizationParams
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from scripts.init_vault import initialize
from second_brain_mcp.native_server import NativeServerSettings, create_app
from tests.native_mcp_test_support import mcp_client, run_uvicorn


class PersonalOAuthTransportTests(unittest.IsolatedAsyncioTestCase):
    async def start_server(self, *, write_enabled=False):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root = initialize(temp / "vault")
        legacy = "legacy-test-bearer" * 3
        app = create_app(NativeServerSettings.from_env({
            "SECOND_BRAIN_ROOT": str(root), "SECOND_BRAIN_MCP_HTTP_TOKEN": legacy,
            "SECOND_BRAIN_MCP_ENABLE_WRITE": "1" if write_enabled else "0",
            "SECOND_BRAIN_MCP_PUBLIC_URL": "https://mcp.example.org",
            "SECOND_BRAIN_MCP_OAUTH_STATE_PATH": str(temp / "private" / "state.sqlite3"),
        }))
        provider = app.state.personal_oauth
        provider.open_enrollment()
        callback = AnyUrl("https://chatgpt.com/connector/oauth/test_callback")
        client = OAuthClientInformationFull(
            client_id="transport-test", client_secret="test-client-secret",
            redirect_uris=[callback], scope="mcp", token_endpoint_auth_method="client_secret_post",
        )
        await provider.register_client(client)
        url = await provider.authorize(client, AuthorizationParams(
            state="state", scopes=["mcp"], code_challenge="a" * 43,
            redirect_uri=callback, redirect_uri_provided_explicitly=True, resource=provider.resource,
        ))
        browser_token = urlsplit(url).path.rsplit("/", 1)[-1]
        provider.approve(provider.pending(browser_token)["id"])
        code = parse_qs(urlsplit(provider.complete(browser_token)).query)["code"][0]
        tokens = await provider.exchange_authorization_code(
            client, await provider.load_authorization_code(client, code))
        running = await self.enterAsyncContext(run_uvicorn(app))
        return running.base_url + "/mcp", tokens, legacy, provider, client

    async def test_oauth_and_legacy_clients_can_initialize_and_list_tools(self):
        url, tokens, legacy, _, _ = await self.start_server()
        for token in (tokens.access_token, legacy):
            async with mcp_client(url, token) as connected:
                names = {tool.name for tool in (await connected.list_tools()).tools}
                self.assertIn("recall_context", names)
                self.assertNotIn("save_memory", names)

    async def test_oauth_advertises_page_creation_separately_from_replacement(self):
        url, tokens, _, _, _ = await self.start_server(write_enabled=True)
        async with mcp_client(url, tokens.access_token) as connected:
            tools = {tool.name: tool.annotations for tool in (await connected.list_tools()).tools}
        self.assertIs(tools["save_memory"].read_only_hint, False)
        self.assertIs(tools["save_memory"].destructive_hint, False)
        self.assertIs(tools["update_memory"].destructive_hint, True)

    async def test_oauth_save_preserves_original_across_retries_and_rotation(self):
        url, tokens, _, provider, client = await self.start_server(write_enabled=True)
        note = {"title": "Garden map", "content": "The north bed contains lavender."}
        async with mcp_client(url, tokens.access_token) as connected:
            first = (await connected.call_tool("save_memory", note)).structured_content
            self.assertTrue(first["commit"]["committed"])
            original = (await connected.call_tool("read_page", {"path": first["path"]})).structured_content
            self.assertIn(note["content"], original["content"])

        grant = await provider.load_refresh_token(client, tokens.refresh_token)
        renewed = await provider.exchange_refresh_token(client, grant, ["mcp"])
        async with mcp_client(url, renewed.access_token) as connected:
            retry = (await connected.call_tool("save_memory", note)).structured_content
            self.assertEqual(retry["duplicate_of"], first["path"])
            self.assertFalse(retry["commit"]["committed"])
            other = {**note, "content": "The south bed contains basil."}
            second = (await connected.call_tool("save_memory", other)).structured_content
            self.assertTrue(second["commit"]["committed"])
            self.assertNotEqual(second["path"], first["path"])
            preserved = await connected.call_tool("read_page", {
                "path": first["path"], "expected_content_sha256": original["content_sha256"],
            })
            self.assertFalse(preserved.is_error)
            self.assertEqual(preserved.structured_content["content"], original["content"])
            added = await connected.call_tool("read_page", {"path": second["path"]})
            self.assertIn(other["content"], added.structured_content["content"])
