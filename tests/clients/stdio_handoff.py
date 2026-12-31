"""Optional offline check with the installed Codex, Claude Code and MCP Inspector CLIs."""

import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile


SETUP = Path(__file__).resolve().parents[2] / "scripts" / "setup_agent.py"
SERVER = "second-brain"
TITLE = "Moon garden markers"


async def exercise(home):
    codex_home = home / ".codex"
    codex_home.mkdir()
    vault = home / "vault"
    env = {
        "PATH": os.environ["PATH"], "HOME": str(home),
        "CODEX_HOME": str(codex_home), "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "MCP_INSPECTOR_SECRET_STORE": "memory",
    }

    def run(*command):
        return subprocess.run(
            command, cwd=home, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=45, check=True,
        ).stdout

    setup = [sys.executable, "-I", SETUP, "setup", "--vault", vault, "--client"]
    (codex_home / "config.toml").write_bytes(run(*setup, "codex"))
    (home / "writer.json").write_bytes(run(*setup, "generic", "--write"))
    run(*setup, "claude-code", "--install")
    health = run("claude", "mcp", "list").decode()
    assert any(SERVER in line and "✔ Connected" in line for line in health.splitlines())
    print("Claude Code connected to the read-only server.")

    def write(tool, **arguments):
        command = [
            "inspector", "--cli", "--config", "writer.json", "--server", SERVER,
            "--method", "tools/call", "--tool-name", tool,
        ]
        for key, value in arguments.items():
            encoded = value if isinstance(value, str) else json.dumps(value)
            command.extend(["--tool-arg", f"{key}={encoded}"])
        response = json.loads(run(*command))
        assert not response["isError"]
        return response["structuredContent"]

    codex = await asyncio.create_subprocess_exec(
        "codex", "app-server", cwd=home, env=env, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=4 << 20,
    )

    async def rpc(request_id, method, **params):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if request_id is not None:
            message["id"] = request_id
        codex.stdin.write(json.dumps(message).encode() + b"\n")
        await codex.stdin.drain()
        if request_id is not None:
            while line := await codex.stdout.readline():
                reply = json.loads(line)
                if reply.get("id") == request_id and "method" not in reply:
                    return reply["result"]
            raise RuntimeError("client stopped")

    try:
        await rpc(1, "initialize", clientInfo={"name": "handoff", "version": "1"},
                  capabilities={"experimentalApi": True})
        await rpc(None, "initialized")
        thread = await rpc(2, "thread/start", cwd=str(home), ephemeral=True,
                           approvalPolicy="never", sandbox="read-only")
        thread_id = thread["thread"]["id"]
        status = await rpc(3, "mcpServerStatus/list", threadId=thread_id, serverName=SERVER)
        tools = next(row["tools"] for row in status["data"] if row["name"] == SERVER)
        assert "save_memory" not in tools and "update_memory" not in tools
        assert all(tool["annotations"]["readOnlyHint"] for tool in tools.values())

        async def read(i, tool="read_page", **arguments):
            return await rpc(i, "mcpServer/tool/call", threadId=thread_id, server=SERVER,
                             tool=tool, arguments=arguments)

        async def recall(i):
            result = await read(i, "recall_context", query=TITLE, mode="fast")
            return {row["path"] for row in result["structuredContent"]["recommended_context"]}

        def committed(path, revision):
            assert re.fullmatch("[0-9a-f]{4,64}", revision)
            expected = run("git", "-C", vault, "rev-parse", "--verify", revision + "^{commit}")
            assert run("git", "-C", vault, "rev-parse", "HEAD") == expected
            return run("git", "-C", vault, "show", "HEAD:" + path)

        before = await recall(4)
        saved = write("save_memory", title=TITLE, page_type="decision", scope="garden",
                      content="Use triangular markers for moonflowers.", valid_from="2025-01-01")
        path = saved["path"]
        assert saved["commit"]["committed"] and path not in before
        raw = committed(path, saved["commit"]["rev"])
        digest = hashlib.sha256(raw).hexdigest()
        assert path in await recall(5)
        result = await read(6, path=path, expected_content_sha256=digest)
        assert result["structuredContent"]["content"].encode() == raw
        assert result["structuredContent"]["content_sha256"] == digest
        print("Codex read the exact decision committed through MCP Inspector.")

        updated = write(
            "update_memory", operation_id="garden-revision", previous_paths=[path],
            expected_hashes={path: digest}, title="Moon garden markers revised",
            content="Use round markers with raised dots for moonflowers.",
            reason="The dots are easier to feel.", scope="garden", effective_at="2025-02-01",
        )
        assert updated["outcome"] == "applied"
        stale = await read(7, path=path, expected_content_sha256=digest)
        assert stale["isError"] and stale["content"][0]["text"] == "source_changed"
        current = await read(8, path=updated["path"])
        assert current["structuredContent"]["content"].encode() == committed(
            updated["path"], updated["commit"])
        print("Codex rejected the stale citation and verified the replacement.")
    finally:
        try:
            await asyncio.wait_for(codex.communicate(), 5)
        except TimeoutError:
            if codex.returncode is None:
                codex.kill()
            await codex.communicate()


if __name__ == "__main__":
    try:
        isolated = sys.platform == "linux" and {name for _, name in socket.if_nameindex()} == {"lo"}
    except OSError:
        isolated = False
    if not __debug__ or not isolated:
        sys.exit("Run with assertions enabled in an isolated Linux network namespace.")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(asyncio.wait_for(exercise(Path(tmp)), timeout=150))
    except Exception as error:
        sys.exit(f"Client check failed ({type(error).__name__}). Check the pinned CLI versions.")
