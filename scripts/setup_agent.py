#!/usr/bin/env python3
"""Try Second Brain or connect a local MCP harness without opening a port."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

SCRIPT = Path(__file__).resolve()
APP = SCRIPT.parents[1]
sys.path.insert(0, str(APP))

from scripts.init_vault import initialize

NAME = "second-brain"
NATIVE = {"codex": "codex", "claude-code": "claude", "gemini": "gemini"}
CLIENTS = (*NATIVE, "cursor", "claude-desktop", "vscode", "opencode", "generic")
TITLE = "Moon garden markers"
DECISION = "Use triangular markers for moonflowers so volunteers can identify them by touch after dark."


def checked_root(path: Path) -> Path:
    root = path.expanduser().resolve()
    if root.is_relative_to(APP) or APP.is_relative_to(root):
        raise ValueError("Choose a vault outside the application checkout.")
    if path.expanduser().is_symlink():
        raise ValueError("Use the real vault path, not a symlink.")
    for name in (".git", "wiki", "wiki/index.md", "wiki/log.md"):
        item = root / name
        present = item.is_dir() if name in (".git", "wiki") else item.is_file()
        if item.is_symlink() or not present:
            raise ValueError("Expected a Second Brain Git vault. Keep this directory and choose a new --vault path.")
    return root


def command(root: Path, write: bool = False) -> list[str]:
    # Preserve the virtualenv interpreter path, even when it is a symlink.
    args = [sys.executable, "-I", str(SCRIPT), "serve", "--vault", str(root)]
    return args + (["--write"] if write else [])


def config(client: str, cmd: list[str]) -> str:
    entry = {"command": cmd[0], "args": cmd[1:]}
    if client == "codex":
        return (f"[mcp_servers.{NAME}]\ncommand = {json.dumps(cmd[0], ensure_ascii=False)}\n"
                f"args = {json.dumps(cmd[1:], ensure_ascii=False)}")
    if client == "opencode":
        obj = {"mcp": {"servers": {NAME: {"type": "local", "command": cmd}}}}
    elif client == "vscode":
        obj = {"servers": {NAME: {"type": "stdio", **entry}}}
    else:
        obj = {"mcpServers": {NAME: entry}}
    return json.dumps(obj, indent=2, ensure_ascii=False)


async def serve(root: Path, write: bool) -> None:
    from mcp.server.stdio import stdio_server
    from second_brain_mcp.mcp_adapter import create_sdk_server
    from second_brain_mcp.server import Vault

    server = create_sdk_server(Vault(root, write_enabled=write, openai_enabled=False))
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


async def probe(cmd: list[str], *, write: bool, sample: str | None = None) -> str | None:
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    params = StdioServerParameters(command=cmd[0], args=cmd[1:])
    async with Client(params, mode="legacy", read_timeout_seconds=20) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
        if not {"read_page", "recall_context"} <= names or ("save_memory" in names) != write:
            raise RuntimeError("Unexpected MCP tool permissions.")

        async def call(name, **arguments):
            result = await client.call_tool(name, arguments)
            if result.is_error or not isinstance(result.structured_content, dict):
                raise RuntimeError(f"Failed MCP call: {name}")
            return result.structured_content

        if sample is None:
            await call("read_page", path="wiki/index.md")
            return
        context = await call("recall_context", query=TITLE, mode="fast", limit=3)
        if sample not in {item["path"] for item in context["recommended_context"]}:
            raise RuntimeError("Could not recall the demo decision.")
        page = await call("read_page", path=sample)
        if DECISION not in page["content"]:
            raise RuntimeError("The source page did not match the example.")
        print(DECISION)
        print(f"Source: {sample}")
        return page["content_sha256"]


def demo() -> None:
    from second_brain_mcp.server import Vault
    from second_brain_mcp.wiki_reader import WikiReader

    with tempfile.TemporaryDirectory(prefix="second-brain-demo-") as tmp:
        # Isolate the disposable Git identity and hooks from the user's settings.
        os.environ["HOME"] = tmp
        os.environ["XDG_CONFIG_HOME"] = tmp
        root = initialize(Path(tmp) / "vault")
        saved = Vault(root, write_enabled=True).save_memory(
            title=TITLE, content=DECISION, page_type="decision"
        )
        if not saved["commit"]["committed"]:
            raise RuntimeError("Could not commit the synthetic decision.")
        digest = asyncio.run(probe(command(root), write=False, sample=saved["path"]))
        page = WikiReader(root).open_page(saved["path"], expected_content_sha256=digest)
        if DECISION not in page["content"]:
            raise RuntimeError("The local reader could not verify the demo decision.")
        print("The local wiki reader verified the same citation.")
    print("Verified read-only MCP recall. Temporary vault removed.")


def install_command(client: str, cmd: list[str]) -> list[str]:
    binary = shutil.which(NATIVE[client])
    if not binary:
        raise ValueError(f"Install {NATIVE[client]} first or omit --install to print configuration.")
    if client == "codex":
        check = subprocess.run([binary, "mcp", "get", NAME], cwd=Path.home(), capture_output=True, timeout=20)
        if check.returncode != 1 or b"No MCP server named 'second-brain' found" not in check.stderr:
            raise ValueError("Could not confirm an unused Codex entry. No settings changed.")
        return [binary, "mcp", "add", NAME, "--", *cmd]
    if client == "claude-code":
        home = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home()))
        settings = home / ".claude.json"
        add = [binary, "mcp", "add", "--scope", "user", "--transport", "stdio", NAME, "--", *cmd]
    else:
        home = Path(os.environ.get("GEMINI_CLI_HOME", Path.home()))
        settings = home / ".gemini" / "settings.json"
        add = [binary, "mcp", "add", "--scope", "user", NAME, cmd[0], "--", *cmd[1:]]
    if settings.exists():
        data = json.loads(settings.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("mcpServers", {}), dict):
            raise ValueError("Unrecognized client settings. Omit --install to print configuration.")
        if NAME in data.get("mcpServers", {}):
            raise ValueError("The client already has a second-brain entry. No settings changed.")
    return add


def setup(args) -> None:
    path = args.vault or (Path.home() / ".local" / "share" / NAME)
    path = path.expanduser()
    if args.install and args.client not in NATIVE:
        raise ValueError("This client uses a config snippet. Omit --install.")
    existing = path.exists()
    if args.vault is None and existing:
        raise ValueError("The default path already exists. Use --vault PATH for a known vault or a new directory.")
    root = path.resolve()
    cmd = command(root, args.write)
    add = install_command(args.client, cmd) if args.install else None
    if existing:
        checked_root(path)
        # Older installers could leave a full wiki and an unborn Git branch.
        head = subprocess.run(
            ["git", "--git-dir=.git", "rev-parse", "--verify", "--quiet", "HEAD^{commit}"],
            cwd=root, capture_output=True, timeout=20,
        )
        if head.returncode:
            raise ValueError("Cannot verify the initial Git commit. Keep this directory and choose a new --vault path.")
    else:
        initialize(path)
        print(f"Created a private vault at {root}", file=sys.stderr)
    asyncio.run(probe(cmd, write=args.write))
    print("Verified local MCP access. " + ("Writes enabled." if args.write else "Read-only."), file=sys.stderr)
    if add:
        subprocess.run(add, check=True, timeout=45, cwd=Path.home())
    else:
        print(config(args.client, cmd))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("demo", help="Run a disposable save and read-only recall example")
    init = modes.add_parser("setup", help="Prepare a vault and print or install MCP settings")
    init.add_argument("--client", choices=CLIENTS, default="generic")
    init.add_argument("--install", action="store_true", help="Register with Codex, Claude Code or Gemini CLI")
    stdio = modes.add_parser("serve", help="Run the local stdio server for an MCP client")
    for sub in (init, stdio):
        sub.add_argument("--vault", type=Path, required=sub is stdio, help="Explicit new or existing vault")
        sub.add_argument("--write", action="store_true", help="Allow the client to change this vault")
    args = parser.parse_args()
    # Never target an inherited Git checkout or adopt the HTTP service's settings.
    for name in list(os.environ):
        if name.startswith(("GIT_", "SECOND_BRAIN_")):
            del os.environ[name]
    try:
        if args.mode == "demo":
            demo()
        elif args.mode == "serve":
            asyncio.run(serve(checked_root(args.vault), args.write))
        else:
            setup(args)
    except KeyboardInterrupt:
        if args.mode == "setup":
            print("Setup interrupted. Retry if the path is unused. Keep any existing directory.", file=sys.stderr)
        return 130
    except ModuleNotFoundError:
        print("Missing dependency. Run with uv run --locked python scripts/setup_agent.py.", file=sys.stderr)
        return 1
    except ExceptionGroup:
        print("MCP connection failed. Check the environment, subprocess access and vault permissions.", file=sys.stderr)
        return 1
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"Setup failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
