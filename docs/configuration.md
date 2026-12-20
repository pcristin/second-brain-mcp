# Configuration and private data

## One application, separate data

Run the same application checkout for development and deployment. Change the
environment and vault location for each instance. Keep local settings in an
external directory with access limited to the service account. Keep the
application checkout free of journals, credentials, data exports and local patches.

The [quick start](../README.md) initializes an independent Git repository with
an attached branch, a local commit identity and no remote. Application updates
do not update this repository. Back up both the Markdown files and private
state. A Git clone alone omits ignored files, credentials and derived state.

| Setting | Purpose |
| --- | --- |
| `SECOND_BRAIN_ROOT` | Vault path. Defaults to `~/.local/share/second-brain`. |
| `SECOND_BRAIN_MCP_HTTP_TOKEN` | Required bearer value of at least 32 characters. Generate a fresh high-entropy value per installation. |
| `SECOND_BRAIN_MCP_PORT` | Loopback listener port. Defaults to 8765. |
| `SECOND_BRAIN_MCP_ENABLE_WRITE` | Set to `1` to register mutation tools. Defaults to disabled. |
| `SECOND_BRAIN_MCP_ENABLE_OPENAI` | Opt into provider-backed features. Defaults to disabled. |
| `SECOND_BRAIN_MCP_PUBLIC_URL` | Exact HTTPS origin for an optional reverse proxy. Omit for local use. |
| `SECOND_BRAIN_MCP_OAUTH_STATE_PATH` | Optional private SQLite file. Requires a configured HTTPS origin. |
| `SECOND_BRAIN_ENV_FILE` | Optional settings file for CLI helpers supporting `--env-file`. The server reads the process environment. |

The service uses `/mcp`. For example, an origin of `https://notes.example.org`
advertises `https://notes.example.org/mcp`. The host and origin allowlists use
the configured origin and local addresses. The optional OAuth adapter supports
ChatGPT connector callbacks. Run its local management command with the same
public origin and state file as the service. Keep each issuer's state separate.

Fast recall runs locally by default. Read-only access can still build local
indexes, record metrics and complete pending recovery. Enabling an AI provider
can send selected queries and eligible content to that provider. Review the
data boundary before enabling semantic retrieval, triage or external evaluation.
The release checks use fixtures and temporary vaults.

## Project mappings and data migrations

Keep project mappings in a private JSON file outside the application. For example,
this mapping groups notes with an explicit project name in their title or scope.

```json
{
  "projects": {
    "Orchard Lab": ["ORCHARD_LAB", "Orchard Lab"],
    "Seed Library": ["Seed Library"]
  }
}
```

Preview the planned changes on a disposable vault first.

```sh
uv run python scripts/migrate_storage_structure.py --root "$SECOND_BRAIN_ROOT" --config "$HOME/.config/second-brain/projects.json"
```

The preview includes changed file counts, project membership and ambiguous
matches. Treat the output as private. The optional `policy` object specifies
`path`, `predecessors`, `title`, `scope`, `effective` (an ISO date) and `body`.
It creates a replacement decision and links the listed earlier decisions.
The migration can also split oversized catalogs and build navigation indexes.
Review the preview and back up the vault before using `--apply`. Normal server
startup does not run the migration.

## Optional deployment examples

The files under `deploy/` are templates. Adapt copies outside the repository.
They assume a dedicated service account, an application under `/opt/second-brain`,
a vault under `/var/lib/second-brain/vault` and settings under `/etc/second-brain`.
Replace documentation addresses and example domains before installing a proxy.
Create only the writable directories needed by the units you choose. Keep
optional workers and schedules disabled until their settings have been reviewed.
The timer intervals are examples. Choose polling and review intervals for your
workload in the installed units.

- The messaging adapter uses `SECOND_BRAIN_OPENCLAW_BIN` and
  `SECOND_BRAIN_OPENCLAW_CONFIG` to locate the client and its configuration.
  The optional review workflow expects a single authorized private recipient.
- For encrypted backup delivery, set `SECOND_BRAIN_S3_ENDPOINT` to an exact
  HTTPS origin, `SECOND_BRAIN_S3_REGION`, `SECOND_BRAIN_OFFHOST_BACKUP_BUCKET`
  and `SECOND_BRAIN_OFFHOST_BACKUP_PREFIX` consistently for the uploader,
  recovery tools and backup health checks. Configure
  `SECOND_BRAIN_OFFHOST_BACKUP_STATE_DIR` for the server's local status check.
  Use a private credentials file created by `scripts/setup_s3_backup.py`.
  The separate uploader environment uses `deploy/backup-requirements.txt`.
- The uploader expects S3-compatible conditional writes, bare MD5 ETags and
  readback verification. Test with a disposable bucket first. Store the
  decryption key separately and verify recovery on an independent machine.

## Sharing changes

Develop framework changes in this repository. Keep site-specific configuration,
real reports and runtime patches local. Review `git diff --cached` before committing.
Scan both the working tree and all reachable commits before sharing. Credential
scanners cannot identify every personal note, so review example text, filenames,
identifiers, documentation and commit metadata separately.
