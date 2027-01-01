<p align="center">
  <img src="docs/second-brain.svg" width="100%" alt="Second Brain — A Markdown memory server for MCP clients">
</p>

<p align="center">
  <a href="docs/agent-quickstart.md">Agent quick start</a> ·
  <a href="#quick-start">Manual setup</a> ·
  <a href="#try-it">Try it</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="docs/configuration.md">Configuration</a> ·
  <a href="CONTRIBUTING.md">Contributing</a> ·
  <a href="LICENSE">MIT license</a>
</p>

**Keep the reason behind a decision when you switch agents.** Your coding
assistant can record why you chose an approach. Weeks later, a different
assistant can find the decision and show you the exact Markdown page.

Second Brain is a local-first [Model Context Protocol](https://modelcontextprotocol.io/)
(MCP) server. Connect your clients to one Git-backed vault. You choose what
to save, can see what changed, and can search it without a model API key.

**Find a decision in your browser.** From the checkout, run this in a private
terminal on your computer with Python 3.12 on a POSIX system.

```sh
python3 scripts/view_wiki.py --demo --browse
```

Open the printed local address and paste the access code. Browse **projects**
→ **maps** to compare two planting maps, or open **All folders** to find the
decision. Why did the volunteers
choose triangular markers? Open **Moon garden markers**, then follow **Field
notes from the dusk trial** to see what they observed. Back on the decision,
check May 31, 2026 and June 1, 2026 to see when ribbed clips replaced the
triangles. **Read source paragraph** opens the exact version for that date.
The [read-only viewer](docs/configuration.md#search-and-browse-a-wiki)
removes the sample vault after ten minutes or when you press Ctrl+C. Omit
`--browse` to open just the verified decision.

**Reading from another device?** [Host the viewer on a VPS](docs/viewer-hosting.md)
and bookmark the HTTPS page. The Docker Compose setup includes a web server,
automatic certificates and a private viewer key. You can also use an existing
nginx site.

## Agent quick start

From a checkout with Git, Python 3.12 and [uv](https://docs.astral.sh/uv/),
try MCP recall in a disposable vault. Your client settings stay untouched.

```sh
uv run --locked python scripts/setup_agent.py demo
```

**Or paste this into a coding agent with local shell access.**

```text
Read https://raw.githubusercontent.com/pcristin/second-brain-mcp/main/docs/agent-quickstart.md
Run the local demo with a temporary vault and synthetic data. Keep the server
read-only. Use MCP to find the decision, open its source and tell me why the
markers are triangular. Show the page path. Leave my settings untouched.
```

**[Connect your agent →](docs/agent-quickstart.md#2-connect-a-client)** The setup
script generates configurations for Codex, Claude Code, Gemini CLI, Cursor,
Claude Desktop, VS Code, OpenCode and other local MCP clients. See the
[tested clients and live handoff](docs/client-compatibility.md).
For an HTTP endpoint, use the
[manual setup](#quick-start).

## Who is it for?

| If you… | What you can do |
| --- | --- |
| Switch between coding agents or IDEs | Save a design decision once. Ask a different client for the rationale without pasting the old chat. |
| Return to a project after a break | Ask for a project briefing, open tasks and the dated decisions behind them. |
| Research or write from many sources | Keep notes separate from raw material. Follow a result to its page and check the original evidence. |

The vault is yours to inspect and correct. Use `git log -p` to see how a
decision changed. You can read your notes even when the server is offline.

## Quick start

Use this route for **Streamable HTTP**. For a client-managed process with
no listening port, follow the [stdio setup](docs/agent-quickstart.md).

You need **Python 3.12**, **Git** and [uv](https://docs.astral.sh/uv/).
Clone this repository, open its directory and run the following in a POSIX shell.

Already have a folder of notes? [Preview a Markdown folder](docs/markdown-preview.md)
before creating a vault. The offline command counts duplicate titles, ambiguous
links and notes that need manual review. It leaves your files in place.

```sh
uv sync --locked --no-install-project
export SECOND_BRAIN_ROOT="$HOME/.local/share/second-brain"
uv run --locked python scripts/init_vault.py
```

Choose a new directory outside the application. The initializer creates a
private Git repository with a wiki index and an activity log. If you already
have a Second Brain vault, set `SECOND_BRAIN_ROOT` to its path and skip the
initializer. If setup stops before the first commit, fix the error and
retry at the same unused path. If the directory already exists, keep it
and follow the [recovery steps](docs/agent-quickstart.md#retry-an-interrupted-setup).

Generate a bearer token for this session and start the server.

```sh
export SECOND_BRAIN_MCP_HTTP_TOKEN="$(uv run --locked python -c 'import secrets; print(secrets.token_urlsafe(32))')"
uv run --locked python -m second_brain_mcp.native_server
```

From a second terminal, run `curl -fsS http://127.0.0.1:8765/healthz` to check
that the server is listening. Connect your MCP client with these settings.

| Client setting | Value |
| --- | --- |
| Transport | Streamable HTTP |
| URL | `http://127.0.0.1:8765/mcp` |
| Authentication | Bearer token from `SECOND_BRAIN_MCP_HTTP_TOKEN` |

The token lives in the shell that started the server. A separate terminal or
desktop client needs the same value. For regular use, supply it to both
processes from your secret manager. Keep it out of chat messages and Git.

## Try it

> **Why do we use triangular markers in the moon garden?**<br>
> Volunteers can identify them by touch after dark.<br>
> *Source · Moon garden markers · decision*

**Start with a read.** Ask your client to call `read_page` with
`{"path":"wiki/index.md"}`. A new vault returns the Wiki Index. The server
starts on loopback with memory writes and external AI providers disabled.

**Record a decision.** If you trust the connected client, stop the server with
`Ctrl+C` and restart it in the same shell with writes enabled.

```sh
SECOND_BRAIN_MCP_ENABLE_WRITE=1 uv run --locked python -m second_brain_mcp.native_server
```

Reconnect, then call `save_memory` with this example.

```json
{
  "title": "Moon garden markers",
  "page_type": "decision",
  "content": "Use triangular markers for moonflowers so volunteers can identify them by touch after dark."
}
```

Check the returned `path` and `commit.committed`. You can inspect the change
with `git -C "$SECOND_BRAIN_ROOT" show --stat HEAD`.

**Recall it in another session.** Call `recall_context` with the following
arguments. Fast recall works locally, including after a read-only restart.

```json
{
  "query": "Moon garden markers",
  "mode": "fast",
  "limit": 3
}
```

Find the decision in `recommended_context` and pass its `path` to `read_page`
to check the original wording. Your assistant can now answer the question
above and cite the decision.

**Check the citation yourself.** From the checkout, search your vault without
starting the server or updating the index.

```sh
python3 scripts/read_wiki.py --vault "$SECOND_BRAIN_ROOT" --search "Moon garden markers"
```

Use the [local reader](docs/configuration.md#read-a-wiki-citation-offline)
with the path and SHA-256 from the citation. If the page changed and is still
visible, the reader asks you to check the new digest. A page that becomes
restricted appears unavailable.

## Architecture

Both transports use the same tool catalog and vault. In stdio mode, the
client starts a local subprocess. In HTTP mode, clients authenticate with a
running server. Each client can have its own write permissions in stdio mode.

```mermaid
flowchart TD
    C["MCP clients"] -->|"stdio or Streamable HTTP"| S["Second Brain server"]
    S -->|"read_page"| V["Markdown vault · Git"]
    S -->|"recall_context"| R["Local retrieval"]
    S -->|"writes enabled"| W["Validated writes"]
    W -->|"commit"| V
    V -->|"index wiki pages"| I["SQLite · text, links, claims"]
    R -->|"rank and cite"| I
    S -->|"search_sources"| E["Retained source material"]
    R -.->|"optional"| P["Semantic retrieval"]
```

- **Storage.** Wiki pages hold the notes. Their [front matter](schema.md)
  records provenance, scope and validity dates. Each vault keeps its history
  separate from the application repository.
- **Recall.** The server splits wiki pages by heading and builds a local SQLite
  index. It combines text, title, entity and graph matches to rank pages.
  Results point back to Markdown so a reader can check the evidence.
- **Sources.** Ordinary wiki recall excludes the raw inbox and retained source
  files. Use `search_sources` when you need to search that material explicitly.
- **Optional AI.** Balanced recall can use embeddings and reranking. Provider
  features can send queries and selected content off the machine. Review
  [configuration and private data](docs/configuration.md) before enabling them.

## More ways to use it

| Goal | Start with |
| --- | --- |
| Catch up on a project and its dated decisions | `project_briefing` |
| Find open tasks and commitments | `list_commitments` |
| Review structured facts or reminders | `list_records` |
| Explore connections between pages | `query_memory_graph` |
| Check index freshness and pending embeddings | `health_status` |

## How well does search work?

The [retrieval comparison](benchmarks/retrieval/results/baseline-1/README.md)
measures whether five results contain all the required sources and their
supporting passages. It compares local search in Second Brain, Basic Memory
and QMD on shared Markdown, then checks session retrieval on LongMemEval-S.
The [excerpt selection rerun](benchmarks/retrieval/results/excerpts-1/README.md)
shows how a different starting point recovered the missing evidence on
31 questions and lost it on two, with the same page rankings.
The [abstention comparison](benchmarks/retrieval/results/abstention-1/README.md)
checks what happens when a question names a familiar project and asks
for a detail its notes never mention.
The [runbook](benchmarks/retrieval/runbook.md) includes a quick check you
can run without peer libraries or a live vault.

## Running your own vault

Keep the application, vault and credentials in separate locations. Read-only
access can still refresh indexes, record metrics and finish recovery work.
Back up private state and raw sources as well as the wiki. Git omits some of
these files. The [deployment examples](deploy/) need local settings before use.
Before updating, read the [changelog](CHANGELOG.md) and check
[what each backup covers and how to rehearse a rollback](docs/upgrades.md).

To check the selected vault locally, run the following from the application
directory. Treat the output as private.

```sh
uv run --locked python tools/lint-wiki
uv run --locked python tools/check-sensitive
```

## Contributing

[Report security problems or accidental disclosures privately](SECURITY.md).

Try the [contributor guide](CONTRIBUTING.md) for a map of the code, test
commands and the release checks. Use invented examples in issues and patches.
Never attach a real vault, token, service log or private configuration.

Run `uv run --locked python scripts/verify_release_candidate.py --revision HEAD`
to test an isolated export of a commit. Only run `scripts/smoke_production_mcp.py`
against a service you control. It uses live credentials and balanced retrieval.

## License

[MIT](LICENSE) © 2026 Second Brain Contributors.
