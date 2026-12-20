"""Regression coverage for sse-starlette process-global shutdown state."""

from pathlib import Path
import tempfile
import unittest

from sse_starlette.sse import AppStatus

from second_brain_mcp.native_server import NativeServerSettings, create_app
from tests.native_mcp_test_support import mcp_client, run_uvicorn


PRIMARY_TOKEN = "t" * 32


class NativeMcpSseStateTests(unittest.IsolatedAsyncioTestCase):
    async def test_server_starts_after_stale_sse_shutdown_state(self) -> None:
        original_should_exit = AppStatus.should_exit
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir) / "vault"
                (root / "wiki").mkdir(parents=True)
                (root / "wiki" / "index.md").write_text(
                    "# Wiki Index\n", encoding="utf-8"
                )
                settings = NativeServerSettings.from_env(
                    {
                        "SECOND_BRAIN_MCP_HTTP_TOKEN": PRIMARY_TOKEN,
                        "SECOND_BRAIN_ROOT": str(root),
                    }
                )
                AppStatus.should_exit = True

                async with run_uvicorn(create_app(settings)) as running:
                    async with mcp_client(
                        f"{running.base_url}/mcp", PRIMARY_TOKEN
                    ) as client:
                        listed = await client.list_tools()

                self.assertIn(
                    "health_status", {tool.name for tool in listed.tools}
                )
        finally:
            AppStatus.should_exit = original_should_exit


if __name__ == "__main__":
    unittest.main()
