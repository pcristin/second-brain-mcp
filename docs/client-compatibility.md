# Client handoff checks

Checked on 2026-12-31 at [321972d7acce](https://github.com/pcristin/second-brain-mcp/commit/321972d7acce7d8bacbbcb8d7d98ea0e92942dbc)
with Linux x86-64, Python 3.12.3 and the locked MCP SDK 2.2.0.
All checks use an invented Moon Garden decision in a disposable Git vault.

| Evidence | Client and version | What passed |
| --- | --- | --- |
| Installed client | Codex CLI 0.180.0, app server | The same read-only thread discovered 37 tools, recalled a new decision over stdio, matched its bytes to Git, rejected a stale digest and opened the replacement. |
| Installed client | MCP Inspector CLI 2.21.0 on Node.js 24.24.0 | The stdio writer listed 56 tools and called `save_memory` and `update_memory`. Both receipts matched Git HEAD at the time of the write. |
| Installed client | Claude Code 2.1.358 | Registered the read-only stdio entry in an empty profile. `claude mcp list` reported Connected. This covers discovery only. |
| Automated SDK test | Python MCP SDK 2.2.0 | Two live sessions shared a vault over authenticated loopback Streamable HTTP and stdio. Both transports passed as writer and as reader. |
| Generated settings | Gemini CLI, Cursor, Claude Desktop, VS Code, OpenCode and generic stdio | [Setup tests](../tests/test_setup_agent.py) checked configuration structure, commands and arguments. These applications were not launched. |

These results cover specific client commands. They make no claim about a
hosted service, OAuth, model tool selection or every tool in the catalog.
Inspector reported zero schema errors and 223 portability warnings across
30 writer tools. For example, some clients may need a different representation
of a nullable type. Test the specific tools you need before adopting a new client.

## Run the automated test

From the checkout, use Python 3.12, Git and uv. No client profiles, provider
credentials or external services are needed.

```sh
uv sync --locked --no-install-project
uv run --locked python -m unittest discover -s tests -p 'test_live_handoff.py'
```

The [test](../tests/test_live_handoff.py) starts a stdio process and a local
HTTP server with a temporary bearer token. It checks that an anonymous request
fails, lists the tools and tries a forbidden save as the reader. It then warms
the reader's search before the writer records the triangular markers decision.
The reader searches again, opens the exact source and compares its SHA-256
and text with the committed Git blob.

Write permission belongs to the server instance. The test restarts the pair
with opposite permissions. With both sessions open, the reader pins the old
page and the writer replaces it with a decision about round markers. The prior
page now points to the replacement, changing its bytes. A read pinned to the
old digest returns `source_changed`. Refresh the citation and review the new
source before relying on it. The test also runs with the transport order reversed.

## Repeat the installed client check

Use a disposable Linux environment with the three CLI versions above installed
as `codex`, `claude` and `inspector` on PATH. Run the dependency sync first.
The [client check](../tests/clients/stdio_handoff.py) uses a temporary home,
a private client configuration for each program and a new vault. It uses the
Codex app server's experimental tool-call API without starting a model turn.
Run it in a network namespace with only the loopback interface.

```sh
unshare --user --map-root-user --net .venv/bin/python -I tests/clients/stdio_handoff.py
```

If your system disallows user or network namespaces, use an offline Linux container
with only loopback and run the Python command there. This optional check is
separate from CI. Keep CLI logs, generated configurations and full paths local.

Expected output from a successful run follows.

```text
Claude Code connected to the read-only server.
Codex read the exact decision committed through MCP Inspector.
Codex rejected the stale citation and verified the replacement.
```
