<p align="center">
  <img src="docs/second-brain.svg" width="100%" alt="Second Brain — A Markdown memory server for MCP clients">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#try-it">Try it</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="docs/configuration.md">Configuration</a> ·
  <a href="CONTRIBUTING.md">Contributing</a> ·
  <a href="LICENSE">MIT license</a>
</p>

**Second Brain gives AI assistants a shared memory you can open in a text editor.**
Connect your Model Context Protocol (MCP) clients to one Markdown vault. Record a
decision in one session, ask about it in another, and follow the answer back to
the page that supports it.

> **Why do we use triangular markers in the moon garden?**<br>
> Volunteers can identify them by touch after dark.<br>
> *Source · Moon garden markers · decision*

The vault has its own Git history. You can inspect changes with `git log -p`,
search locally without a model API key, or move to another client without
moving your notes.

## Quick start

You need **Python 3.12**, **Git** and [uv](https://docs.astral.sh/uv/).
Clone this repository, open its directory and run the following in a POSIX shell.

```sh
uv sync --locked --no-install-project
export SECOND_BRAIN_ROOT="$HOME/.local/share/second-brain"
uv run --locked python scripts/init_vault.py
```

Choose a new directory outside the application. The initializer creates a
private Git repository with a wiki index and an activity log. If you already
have a Second Brain vault, set `SECOND_BRAIN_ROOT` to its path and skip the
initializer.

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

## Architecture

```mermaid
flowchart TD
    C["MCP clients"] -->|"Streamable HTTP"| S["Second Brain server"]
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

## Running your own vault

Keep the application, vault and credentials in separate locations. Read-only
access can still refresh indexes, record metrics and finish recovery work.
Back up private state and raw sources as well as the wiki. Git omits some of
these files. The [deployment examples](deploy/) need local settings before use.

To check the selected vault locally, run the following from the application
directory. Treat the output as private.

```sh
uv run --locked python tools/lint-wiki
uv run --locked python tools/check-sensitive
```

## Contributing

Try the [contributor guide](CONTRIBUTING.md) for a map of the code, test
commands and the release checks. Use invented examples in issues and patches.
Never attach a real vault, token, service log or private configuration.

Run `uv run --locked python scripts/verify_release_candidate.py --revision HEAD`
to test an isolated export of a commit. Only run `scripts/smoke_production_mcp.py`
against a service you control. It uses live credentials and balanced retrieval.

## License

[MIT](LICENSE) © 2026 Second Brain Contributors.
