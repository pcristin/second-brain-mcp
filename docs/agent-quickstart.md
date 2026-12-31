# Agent quick start

Give two assistants the same source of truth. A coding agent can record a decision,
then a research assistant can retrieve the original page in a fresh session.

**Try the demo before connecting a client.** It takes one command in a checkout.
The persistent setup is separate. It uses local MCP over standard input and output
(stdio), so your client starts the server on demand. No open port, background
service, bearer token or model API key is needed.

[Run the demo](#1-run-the-demo) · [Connect a client](#2-connect-a-client) ·
[Check the connection](#3-check-the-connection) · [Share a vault](#4-share-a-vault-between-clients)

## 1. Run the demo

For an agent following the README prompt, **stop after this section**. Report the
answer and source path the command actually returned. If a step fails, report the
failed step. Leave existing vaults and client settings alone.

Use Git, Python 3.12 and [uv](https://docs.astral.sh/uv/) on the same machine as
the client. If you already have the checkout, skip the clone. Otherwise use a new
directory, leaving existing work untouched.

```sh
git clone https://github.com/pcristin/second-brain-mcp.git
cd second-brain-mcp
```

Run this from the repository root.

```sh
uv run --locked python scripts/setup_agent.py demo
```

The demo creates a temporary Git vault, saves one fictional decision and starts
a read-only server. An MCP client calls `recall_context` in fast mode, follows
the result with `read_page` and checks the original text. After the server
stops, the [local wiki reader](configuration.md#read-a-wiki-citation-offline)
checks the same path and digest. The script removes the temporary vault on
exit. The checkout and the uv environment remain available.

Expected output includes the decision and a path with the current date.

```text
Use triangular markers for moonflowers so volunteers can identify them by touch after dark.
Source: wiki/decisions/YYYY-MM-DD-moon-garden-markers.md
The local wiki reader verified the same citation.
Verified read-only MCP recall. Temporary vault removed.
```

For a separate, hands-on demo, you can [open the Moon Garden decision in
your browser](configuration.md#open-a-citation-in-your-browser) from a
private terminal. Keep the access code out of agent chats.

## 2. Connect a client

Only do this when you want a persistent vault. Keep the checkout in a location
you trust. The launcher uses absolute paths to its Python environment and the
vault. Moving either one requires updating the client entry.

### Preview the configuration

```sh
uv run --locked python scripts/setup_agent.py setup --client cursor
```

Replace `cursor` with your client from the table. See the
[client checks](client-compatibility.md) for tested versions and scope.
The command creates a private
Git vault at `~/.local/share/second-brain`, verifies an MCP read and prints the
client configuration. It leaves client settings alone. The output contains local
paths, so keep it private. Choose an existing vault explicitly with `--vault PATH`.
To create a vault elsewhere, pass a new directory with the same flag.

| Client | `--client` | How to connect |
| --- | --- | --- |
| [Codex](https://developers.openai.com/codex/mcp/) | `codex` | Use `--install` or merge the TOML server entry into your user config. |
| [Claude Code](https://code.claude.com/docs/en/mcp) | `claude-code` | Use `--install` for user scope or merge the JSON entry into private MCP settings. |
| [Gemini CLI](https://geminicli.com/docs/tools/mcp-server/) | `gemini` | Use `--install` for user scope or merge `mcpServers` into your user settings. |
| [Cursor](https://cursor.com/docs/context/mcp) | `cursor` | Merge the entry into the global `mcp.json` under `mcpServers`. |
| [Claude Desktop](https://modelcontextprotocol.io/docs/develop/connect-local-servers) | `claude-desktop` | Merge the entry into `claude_desktop_config.json` under `mcpServers`. |
| [VS Code](https://code.visualstudio.com/docs/agent-customization/mcp-servers) | `vscode` | Run **MCP: Open User Configuration** and merge the entry into `servers`. |
| [OpenCode](https://opencode.ai/docs/mcp-servers/) | `opencode` | Merge the local command under `mcp.servers` in your user configuration. |
| Other local MCP clients | `generic` | Use the printed command and arguments with stdio transport. |

Merge only the `second-brain` entry. Preserve existing servers. If an entry with
that name exists, review it before changing anything. A client that can run the
command can read your vault. It may share returned text with its own model
provider even when the server runs locally.

### Retry an interrupted setup

Both setup commands build a new vault in a private folder next to the
requested path. The final directory appears only after Git commits the
initial wiki. If Git is missing, install it and check `git --version`.
If the requested path is still unused, rerun the same command. A hard
stop can leave a temporary `.second-brain-init-*` folder. You can leave
it in place. A retry starts fresh.

If the path already exists, keep it intact. Setup may have finished creating
the vault before the client connected. Inspect the files and check
`git -C "/path/to/vault" --git-dir=.git log -1` locally, substituting the
actual directory. For a vault you recognize with a valid commit,
use `setup --vault PATH` or skip initialization for HTTP. If the commit
is missing or you are unsure, choose a new directory with `--vault`
for client setup or `--root` for `init_vault.py`. For HTTP, also set
`SECOND_BRAIN_ROOT` to the new location.

### Optional CLI registration

For Codex, Claude Code or Gemini CLI, install the desired client first.
Pick **one** command below. Each invokes that client's own CLI to register the
server for your user account. The explicit path also works after the preview.

```sh
uv run --locked python scripts/setup_agent.py setup --client codex --vault "$HOME/.local/share/second-brain" --install
uv run --locked python scripts/setup_agent.py setup --client claude-code --vault "$HOME/.local/share/second-brain" --install
uv run --locked python scripts/setup_agent.py setup --client gemini --vault "$HOME/.local/share/second-brain" --install
```

The launcher keeps write tools and external AI integrations disabled by default.
For clients that only support HTTP, use the [authenticated HTTP setup](../README.md#quick-start).

## 3. Check the connection

Restart the client or reload its MCP servers. In a new conversation, ask it to
use the server by name.

> Use the second-brain MCP server to call read_page with path wiki/index.md.
> Tell me the page heading and whether save_memory is available. Make no changes.

A new vault returns **Wiki Index**. A read-only client should have no
`save_memory` tool. The disposable demo decision is intentionally absent.

## 4. Share a vault between clients

If you want one trusted client to create notes, preview its configuration with
`--write`. Keep the other client read-only.

```sh
uv run --locked python scripts/setup_agent.py setup --client codex --write --vault "$HOME/.local/share/second-brain"
uv run --locked python scripts/setup_agent.py setup --client vscode --vault "$HOME/.local/share/second-brain"
```

Use the respective entries in the two clients. Then try a handoff.

1. Connect both clients. In the writer, ask to save the **Moon garden markers** decision from the
   demo. Verify the returned path and `commit.committed` before relying on it.
2. In the connected reader, ask why the markers are triangular. Request
   `recall_context` with `mode=fast`, followed by `read_page` on the suggested path.
3. Compare the path to the writer's receipt and the reason to the saved decision.
   Keep the page's `content_sha256`. On a later read, pass it as
   `expected_content_sha256`. If you get `source_changed`, refresh the citation
   and check what changed before using the new text.

### Recall a registered project

Use `list_projects` to find the registered name, alias, ID or definition path.
For example, if a release note belongs to the registered project Cedar and
has the scope `QA`, both of these requests can find it.

```json
{"query": "release checklist", "project": "Cedar"}
```

```json
{"query": "release checklist", "project": "Cedar", "scope": "QA"}
```

The first `recall_context` call searches member pages across scopes. The
second narrows the search to the exact page scope. Tags and page types can
also narrow the results. Explicit memberships take precedence. A page without
one qualifies when its scope uniquely identifies the project. A shared prefix
alone is insufficient. Unknown or ambiguous projects return an error.

Project recall covers wiki pages only. Personal records, original captures
and imported reports are omitted. Use `project_catchup` for checkpoints,
decisions and tracked tasks. These filters leave client permissions unchanged.

## Troubleshooting and removal

For setup and indexing questions, run the
[offline diagnostic](configuration.md#share-a-setup-diagnostic). It works even
when the server is stopped. Keep the command, paths and detailed logs private.

- **Existing directory** · A fresh vault needs a new directory. For an existing
  Second Brain Git vault, pass its real path with `--vault`. The setup script
  never adopts a vault from `SECOND_BRAIN_ROOT`.
- **No tools** · Check that the client can start local processes and access the
  checkout. Run `demo` in a normal terminal. If you moved the checkout, regenerate
  the configuration. For a remote client, see [configuration](configuration.md).
- **Registration refused** · Check for an existing `second-brain` entry and
  verify the selected CLI is on your path. Run without `--install` to review the
  configuration. A vault created before an error remains available.
- **Disconnect** · Remove just the `second-brain` entry in the client's MCP
  settings and restart the client. Your Markdown files and Git history remain
  in the vault.
