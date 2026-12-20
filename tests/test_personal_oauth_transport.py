"""Verify OAuth principals over the official MCP client transport."""

from pathlib import Path
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

from mcp.server.auth.provider import AuthorizationParams
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from second_brain_mcp.native_server import NativeServerSettings, create_app
from tests.native_mcp_test_support import mcp_client, run_uvicorn


class PersonalOAuthTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_oauth_and_legacy_clients_can_initialize_and_list_tools(self):
        with tempfile.TemporaryDirectory() as temp:
            legacy = "legacy-test-bearer" * 3
            app = create_app(NativeServerSettings.from_env({
                "SECOND_BRAIN_ROOT": temp, "SECOND_BRAIN_MCP_HTTP_TOKEN": legacy,
                "SECOND_BRAIN_MCP_PUBLIC_URL": "https://mcp.example.org",
                "SECOND_BRAIN_MCP_OAUTH_STATE_PATH": str(Path(temp) / "private" / "state.sqlite3"),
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
            async with run_uvicorn(app) as running:
                for token in (tokens.access_token, legacy):
                    async with mcp_client(running.base_url + "/mcp", token) as connected:
                        tools = await connected.list_tools()
                        self.assertIn("recall_context", {tool.name for tool in tools.tools})
