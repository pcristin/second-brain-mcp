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
ChatGPT and [hosted Claude connectors](#connect-claude-to-a-personal-vault).
Run its local management command with the same public origin and state file
as the service. Keep each issuer's state separate.

Fast recall runs locally by default. Read-only access can still build local
indexes, record metrics and complete pending recovery. Enabling an AI provider
can send selected queries and eligible content to that provider. Review the
data boundary before enabling semantic retrieval, triage or external evaluation.
The release checks use fixtures and temporary vaults.

### Project briefing verification

Read verification is off by default. To opt in, set
`SECOND_BRAIN_TRIAGE_ENABLED=1` and `SECOND_BRAIN_JEV_READ_VERIFICATION=1`
in both the server and project worker environments. Supply the TypeSafe
credential privately through `TYPESAFE_API_KEY` or `TYPESAFE_AI_API_KEY`.
The default preview mode works. Both processes must use the same model
and verification settings. Requests share the local provider budget.

A briefing can send an eligible note larger than 12,000 bytes to the
verifier. It checks the complete note, including any correction at the
end. The ordinary `verify_answer` limit stays at 12,000 bytes per source.

One synchronous check fits up to eight sources and 48,000 bytes of
canonical JSON, including the questions. If the evidence needs more room,
the briefing queues work for the project worker. The batched strategy
repeats the cited evidence in each request and checks all remaining sources
before accepting a claim. With `SECOND_BRAIN_TRIAGE_MODEL=jev-1.14.0` and
`SECOND_BRAIN_JEV_PROJECT_FULL_CONTEXT=1`, the worker checks each claim
against the whole project in one request. That request must fit within
512 sources and 1,100,000 canonical JSON bytes. Provider limits still apply.

Above 550,000 bytes, full-context verification tries a smaller representation.
It sends each source path and complete body. Sources with the same
combination of `privacy`, `review_required`, `trust_zone`, `retention`,
`taxonomy_version` and `triage_category` share a single copy of those
fields. In this format titles, dates, status and authorship stay inline.
A generated project link can refer back to its source by self-reference.

If the request still exceeds 825,000 bytes, the worker also measures a
compact JSON table sent as a [text state](https://docs.typesafe.ai/concepts/state).
Each row carries one complete source, with named columns and zero-based
references to shared attributes and project IDs. The title can refer to
an opening level-one heading only when the body starts, after optional
whitespace, with `# `, the exact nonempty title and a line feed. A later
heading or a `##` heading leaves the title intact. An update date identical
to the creation date can refer to it. Other dates, custom fields and unrecognized
links stay with their source. The worker selects a table only when the
whole request, including JSON escaping and questions, is smaller.

The original file hashes and generated triage receipt IDs stay bound to
the request through a single digest. Source screening and the worker's
local checks use the originals. The provider can still reject a request
that fits the byte limit. [Jev's context limits](https://docs.typesafe.ai/models#context-length)
apply to tokens. For example, `provider_http_status_413` means the
provider rejected the request as too large. No response body is logged.

To process one queued request manually, use the synced application
environment and the service's private settings. This can incur a provider
charge. If the settings are in a trusted file of `NAME=value` lines, set
`SECOND_BRAIN_ENV_FILE` to its path and `SECOND_BRAIN_ROOT` to the vault
directory in your shell. The shell expands the root before the worker loads the
file. Check for conflicting environment variables, which take precedence.

```sh
.venv/bin/python scripts/verify_project_state.py --env-file "$SECOND_BRAIN_ENV_FILE" \
  --root "${SECOND_BRAIN_ROOT:?Set the vault directory in this shell}" --max-batches 1
```

If you already export all settings, omit `--env-file "$SECOND_BRAIN_ENV_FILE"`.
The worker only loads a file when the flag is present. A result with
`"reason": "verification_disabled"` means the worker did no checks.

Check `verification.progress` for pending or blocked work and
`verification.diagnostics.claims` for the reason. Oversized, excluded or
changed evidence keeps the claim out of current decisions and next actions.
After correcting a source, request a fresh briefing. The worker checks
the source hashes again before dispatch.

## Read a wiki citation offline

The vault owner can use Python 3.12 on a POSIX system to check a decision
from the checkout. Supply the real vault directory, including on a read-only
mount. Each invocation scans the wiki in memory. It leaves Git, pending
operations, indexes and metrics alone. It starts no server or provider.

```sh
python3 scripts/read_wiki.py --vault "$SECOND_BRAIN_ROOT" --search "Moon garden markers"
```

Omit `--search` to list pages. Add `--scope garden` to both commands for
a project. The default `global` matches global and legacy unscoped pages
only. Search matches a substring of the title or displayed body, ignoring case.

To verify an agent's citation, copy its `path` and `content_sha256` into the
prompts. You can also use the path and digest from a search result.

```sh
printf 'Wiki path  '
IFS= read -r page
printf 'SHA-256  '
IFS= read -r digest
python3 scripts/read_wiki.py --vault "$SECOND_BRAIN_ROOT" --open "$page" --sha256 "$digest"
```

The digest covers the original file bytes, including front matter and line
endings. The reader checks the current file and never retrieves old revisions.
If it changed and remains visible, check the new digest. An unavailable page
may have moved, become restricted or belong to another scope.

The reader displays the Markdown body as terminal text. It omits front
matter and replaces recognized wiki links and simple inline links with
the titles of uniquely matched visible pages. Unresolved links contribute
no title or destination. Links and backlinks carry their own digests.
Ordinary prose in an allowed page remains visible. Keep the output private.

Only regular UTF-8 Markdown files up to 1 MiB under `wiki/` qualify. The
reader requires unambiguous [front matter](../schema.md) with explicit
`personal` or `public` privacy and canonical or reviewed trust. Sources
require `trust_zone: reviewed`. It skips pages awaiting review, retractions,
protected pages including people and goals, sensitive material, hidden
directories, symlinks and hard links. It builds its own listing because
wiki indexes, activity logs and generated navigation can name hidden pages.

## Open a citation in your browser

Run this local mode on the computer with the browser. For a remote machine,
follow [the authenticated HTTPS setup](viewer-hosting.md) instead.

From the checkout on your own computer, run the following in a private
terminal with Python 3.12 on a POSIX system. The demo creates a disposable
wiki containing a single Moon Garden decision.

```sh
python3 scripts/view_wiki.py --demo
```

1. Open the printed `http://127.0.0.1` address, including the port, on the
   same computer. Paste the terminal code and select **Open citation**.
2. Read **Why triangles?** and compare the wiki path and SHA-256 under
   **Verified source**. Expand **What was verified?** for the scope of the check.
3. Close the tab and press Ctrl+C in the terminal. The viewer also stops
   automatically ten minutes after launch. Stopping it invalidates the code
   and removes the demo. A page already visible in a browser can stay visible.

For your own citation, use the `page` and `digest` values from the
[terminal reader](#read-a-wiki-citation-offline) above. Include the same
`--scope` if you selected a project.

```sh
python3 scripts/view_wiki.py --vault "$SECOND_BRAIN_ROOT" --open "$page" --sha256 "$digest"
```

The viewer rechecks visibility and the original file digest on every open.
If the file changed, check the updated citation before launching again.
It renders headings, paragraphs, emphasis, quotes, lists and code. It uses
the same link filtering as the terminal reader, shows raw HTML as text and
loads no remote images, fonts or scripts.

This is a single-owner loopback service. Keep the code private, avoid
recorded terminals and never forward the port. The code goes in the form
body. This local single-citation mode sets no cookies, writes no request logs and sends
`Cache-Control: no-store`. It never starts MCP or calls a provider. Enabling
writes in your MCP configuration gives the viewer no editing permissions.

## Search and browse a wiki

Use `--browse` to give one reader access to **all eligible pages** in the
scopes you select, including new pages that become eligible while the viewer
is running. For access to just one page, [pin a citation](#open-a-citation-in-your-browser).
For another computer, use [hosted browsing](viewer-hosting.md#enable-search-and-navigation).

Try the eleven-page Moon Garden demo on your own computer.

```sh
python3 scripts/view_wiki.py --demo --browse
```

Enter the terminal code. Under **Folders**, select **projects** and then
**maps**. Both maps have the same title. Their paths distinguish the north
and south beds. On a phone, open **Folders & dates** first.

Select **All folders**, then search for `triangular markers`. Open
**Moon garden markers** and follow **Field notes from the dusk trial**.
**Links to this page** shows which pages refer back. Use **Back to results**
even after several links, or your browser's Back button to retrace one step.
The results keep the query, filters, page and keyboard focus.

For your own vault, name each exact scope you want to include. Without
`--scope`, only `global` is included. Do not combine `--browse` with `--open`
or `--sha256`.

```sh
python3 scripts/view_wiki.py --vault "$SECOND_BRAIN_ROOT" --browse --scope global --scope garden
```

- Browse without typing. A folder includes its descendants. Follow the
  breadcrumb to go up. Large trees show the current branch, with alphabetical
  ranges for folders with more than 32 children. No files are moved.
- Use **Created** to narrow a large folder to a year or month. **Undated**
  groups pages with no usable date. Counts show how many pages you would
  see if you changed just that selection. **Clear filters** stays in the
  current folder. **All folders** keeps your other filters.
- Use **Jump to page** for lists longer than seven results pages. Opening a
  note and returning keeps the selected folder and date.
- Leave the search box empty to browse by path. Scope and type narrow the
  results. Links and backlinks still span all scopes selected at launch.
  A search matches a phrase in a title or visible page text, ignoring case
  and repeated spaces. Exact titles come first, then other title matches,
  then body matches. Each group is ordered by wiki path.
- If a link has multiple visible targets, **Choose a page** shows their
  paths and scopes. An unavailable link has no destination. Try **The
  lantern walk** in the demo to see both cases.
- The viewer reads the wiki again on every request. If a page or its
  visible decision history changes, use **Refresh citation** to check the
  new version. An unavailable page has no refresh link. If the list changes
  between pages, restart from the first page with your filters intact.
- Browsing uses a ten-minute, single-reader session with an HttpOnly,
  SameSite cookie. Keep the loopback port private. Search text goes in
  a form body and history uses temporary IDs. A fixed script on result lists
  toggles the mobile panel and remembers the selected row number and a random list ID in that tab's
  history. Browser Back restores focus when the list order is unchanged.
  With scripts disabled, the folder panel stays visible. Use **Back to results** to restore focus.
  Notes and sign-in screens run no scripts. Older views can expire.
  Sign out and close displayed pages when finished. Stop the local viewer
  with Ctrl+C to invalidate the terminal code.

### Check which decision applied

In **Moon garden markers**, the heading describes the cited version today.
**Current decision** shows the replacement. Set **As of (UTC)** to May 31,
2026 and choose **Check date**. The original decision used triangular
markers. June 1 selects ribbed clips. Choose **Read source paragraph** to
open the matching version at its first paragraph or quote. The short digest
beside the link identifies the target. **Verified citation** shows the full
SHA-256 of the page you opened, including its metadata and original line
endings. This verifies which file you saw. Review its context before relying
on the excerpt. A page with no paragraph opens at the top.

The date is midnight UTC at the start of the selected day. **Show current**
uses the present instant. These checks use [effective dates and explicit
replacement links](../schema.md#wiki-page-front-matter) among visible,
active decisions in the same scope. The **Created** filter only narrows
search results. The viewer never consults Git history. Hidden and retracted
pages supply no links, titles or dates.

Missing or conflicting dates, competing replacements and cycles have
separate messages. A history larger than 64 linked decisions has no
automatic selection. Dates travel in a private form submission and stay
in session memory. A single pinned citation can show its own effective
dates. It has no history controls and never infers dates from other files.

## Connect Claude to a personal vault

Use a publicly reachable HTTPS endpoint with OAuth enabled. For a local
Claude Code process, see the [stdio setup](agent-quickstart.md#2-connect-a-client).

**Organization owner.** Under **Organization settings → Connectors**, add a
custom **Web** connector named **Second Brain**. Enter the full MCP URL, for
example `https://notes.example.org/mcp`. Choose **OAuth** and **Automatic
registration (DCR)**. Leave auto-connect off and the credential and extra
header fields empty. Save the connector. The vault owner will sign in
separately. See [Claude's connector settings](https://claude.com/docs/connectors/custom/add-unlisted).

**Vault owner.** Keep enrollment closed until you're ready to connect.
Use the [local management command](#checking-an-oauth-connection) below
with `open-enrollment` in place of `status`. Within ten minutes, click
**Connect** beside Second Brain in your own Claude account. Check that the
waiting page is on your server and shows `claude.ai` as the destination.
Run the same local command with `approve REQUEST_ID` using only the ID
from that tab. Leave it open until Claude reconnects. Approval closes
enrollment and cancels other pending requests. If you cancel, run
`close-enrollment`.

The [hosted Claude callback](https://claude.com/docs/connectors/building/authentication)
is exactly `https://claude.ai/api/mcp/auth_callback`. Claude can register
without a client secret and uses S256 PKCE. ChatGPT registrations still
require a secret. Every new connection requires local approval.

**Every approved connection can read the shared vault.** When writes
are enabled, a project selection limits which notes the connection can
change. Never approve a teammate's request or put a
personal bearer token in a shared connector. Consider your organization's
data policies before bringing personal content into work conversations.

### Default project for a connection

On the server, use `list_projects` to identify the registered project. Add
`--project` when approving the exact request ID from your own browser.
The option accepts a project name, alias, definition path or ID. Use the
same vault as the service. An unknown or ambiguous selection stops approval.
The approved project sets a default for reads and a limit for writes.

```sh
uv run --locked python -m second_brain_mcp.oauth_admin \
  --state "$SECOND_BRAIN_MCP_OAUTH_STATE_PATH" approve REQUEST_ID \
  --vault "$SECOND_BRAIN_ROOT" --project "Cedar"
```

To preselect a project for future approvals, put an optional owner-only
JSON file beside the private OAuth state. Append `.projects.json` to the
entire state filename. For example, `state.sqlite3` uses
`state.sqlite3.projects.json`. Map an exact registered callback URL to a
stable project ID from your vault. Use real IDs only in your private file.

```json
{
  "https://claude.ai/api/mcp/auth_callback": "11111111-1111-1111-1111-111111111111"
}
```

Keep the file outside the checkout, wiki and version control. Run the same approval command
without `--project` to use the matching default. The local approval command
reads the file. Missing entries leave the connection unfiltered. The owner
can override one approval with `--project` or opt out with `--no-project`.
The selection survives renewal on versions that support project defaults.
An older server ignores the preference and may discard it during renewal.
After a rollback, verify the project ID and reconnect on a supported version
if needed. Changes to the file apply to future approvals only. To change
an existing connection's default project, reconnect and approve the new
request with your chosen project. Static clients are unchanged.

The default applies to `recall_context`, `answer_context`, `search_wiki`,
`semantic_search_wiki`, `hybrid_search_wiki` and `list_recent`. An explicit
`project` overrides it. Exact page scope, tags and page types narrow the
selection where supported. Defaulted recall and answers can also surface
facts and reminders in the project's exact scope. Explicit project filters
are wiki-only. For records, tasks, agendas, daily and
periodic reviews, situations, conditions, inventory and incident lookups, an
omitted scope defaults to the project's exact scope or its registered name.
If that scope is ambiguous, wiki results omit personal cues and structured
lookups require an explicit scope.

Explicit lookups and direct reads can still reach other projects. Use
separate vaults if the contents must be private from other connections.

### Writes from a project connection

Write tools still require an installation with writes enabled. Each tool
call uses the project ID from the approved grant. A search with a different
project never changes that grant. Connections approved without a project
and static clients keep their existing permissions.

- Saves, captured originals, ingested sources and replacement notes carry
  the approved ID when first written. The same note saved under two
  different projects produces two independent pages. A local label such
  as `QA` can be used in both. Naming another registered project as the
  destination is rejected.
- Updating, retracting, restoring or forgetting a note requires that it
  belong exclusively to the approved project. A legacy page without
  `project_memberships_json` qualifies only if its scope identifies that
  project unambiguously and any standalone `project_id` agrees. Shared
  pages, project definitions, empty or malformed membership lists
  and mixed-project updates are rejected. `allow_cross_scope` cannot
  override ownership. Existing hash, protection and confirmation checks
  still apply.
- Standalone tasks and personal records use the project's unique primary
  scope. A task attached to a note follows that note's membership.
  A situation tracking that exact task can follow the note's narrower
  label. If the label is global, ambiguous or belongs to another project,
  the server rejects both the task change and the linked update.
- Source ingestion, concept drafts and captures can request review. This
  includes automatic review of sensitive captures. `list_reviews` shows
  only entries belonging to the approved project, including raw results.
  An older capture without a project label on its review must have a
  verifiable original that identifies the project.
  When an owner promotes an entry, the new note keeps that project.
- Project connections cannot register projects, administer the review
  queue, apply triage or gardening, consolidate pages, undo operations,
  or ingest and replay connector events. Use an unrestricted owner
  connection for those operations.

This policy also applies to existing grants with a project ID. No project
is assigned retroactively to unlinked notes. A rollback to older releases
can remove these write checks even if the grant still carries a project.
Keep project clients disconnected or disable writes during such a rollback.

## Checking an OAuth connection

Keep the private OAuth database outside the application checkout. Preserve
the same file and HTTPS origin across upgrades and rollbacks. Run this
command as the service account with the service environment loaded, before
and after a restart.

```sh
uv run --locked python -m second_brain_mcp.oauth_admin \
  --state "${SECOND_BRAIN_MCP_OAUTH_STATE_PATH:?set the OAuth state path}" status
```

`renewable_grants` counts unexpired refresh tokens with usable client
registrations. Check the connection from the client too. The server cannot
tell whether the client still holds its latest token. A one-hour access
token can expire while the connection remains renewable.

The local command shows the last 256 recorded events in order, each with
a UTC timestamp and an event type. History starts when you upgrade. It
contains no tokens, client identifiers, URLs or request bodies. Keep it private.

| Event | What happened |
| --- | --- |
| `issued`, `rotated` | The server issued a new grant or replaced its refresh token. |
| `refresh_reuse`, `refresh_conflict` | A previously used token reached the token endpoint, or a competing exchange consumed it first. Replay protection invalidated that grant. |
| `client_revoked`, `client_revoked_spent` | A client requested revocation with a current or previously rotated token. |
| `owner_revoked_all` | The local operator ran `revoke-all`. |
| `expired_refresh_purged` | Cleanup removed expired refresh tokens. The timestamp marks cleanup and can be later than expiry. |

If a grant is gone, reconnect through the client. Use `open-enrollment` in
place of `status` for a ten-minute pairing window. Approve only the request
ID displayed in your own waiting browser tab with `approve REQUEST_ID`.
Approval closes enrollment. Use `close-enrollment` if you cancel. Never
share a callback URL or retry an old refresh token by hand.

### When reads work but saving asks for approval

OAuth connects a client. The client can still ask for permission before
calling a tool. With writes enabled, `save_memory` advertises an additive
write. It creates a page or reports an existing duplicate. Replacing an
existing page with `update_memory` remains a destructive write.

If a client caches tool definitions, refresh its tool list after an upgrade.
An approval alone cannot confirm that a note was saved. Check the returned
path and commit receipt, then use `read_page` to verify the content. If the
receipt is missing, search for the note before trying again.

## Health on a low-traffic server

`health_status` can report a healthy service while `reliability.slo.status`
is `insufficient_data`. A personal server or new release may have too few
requests to judge latency or success rates. Each entry in
`reliability.slo.checks` shows `samples` and `required_samples`. Leave the
server running normally while it collects evidence. A measured failure
still degrades health even when other checks need more samples.

### Share a setup diagnostic

Run the offline check from the installed checkout with its locked Python
environment. Supply the actual vault directory and the transport you use.
It works on a read-only POSIX mount. Keep the command line private.

```sh
.venv/bin/python -I scripts/diagnose.py --vault "$SECOND_BRAIN_ROOT" --transport stdio
.venv/bin/python -I scripts/diagnose.py --vault "$SECOND_BRAIN_ROOT" --transport http --json
```

For stdio, add `--write` only if your launcher uses that flag. It describes
the setup and grants no permissions. For HTTP, run with the same process
settings as your service. Unset write and provider switches default to off.
The report describes the selected configuration. It cannot discover another
process's settings, confirm authentication or test provider connectivity.
It starts no server, indexing job or provider call and records no traffic.

Text omits unmeasured counts. JSON includes them as `null` and adds a
schema version. Both formats use the same allowlist. Review them before
sharing. An issue usually needs just the relevant codes. Even aggregate
counts can be private. Never attach the command, raw health output or logs.

| Code | What to do |
| --- | --- |
| `provider_disabled` | Use local search. A local-only installation can be healthy without embeddings. |
| `index_fresh` | Keep using the current index. Freshness also appears in the index field when other codes apply. |
| `index_missing`, `index_unavailable` | Check the selected vault and whether indexing has run. Retry during an idle period. Keep existing files intact. |
| `retrieval_stale` | Check the last local refresh before relying on search. |
| `queue_progressing` | Wait for the running batch or bounded retry. Older failed rows can remain in the counts. |
| `vectors_pending`, `queue_stalled`, `queue_failed` | Inspect the worker and last batch locally. Check configuration before any retry. |
| `embedding_config_missing`, `provider_config_invalid` | Check provider settings privately. Leave external access disabled unless you intend to use it. |
| `slo_insufficient_data` | Wait for normal use. There are too few current-release samples to judge performance. |
| `slo_status_unknown`, `slo_failing` | Inspect the local metrics file or measured failure before drawing conclusions. |

The command hashes Markdown locally and checks a bounded in-memory copy of
the retrieval database. It leaves the database and its schema untouched.
Busy or WAL databases, files over 256 MiB and unsafe entries can make the
index unavailable for this check. Queue counts cover the configured embedding
space. In a Git checkout the only external command is a read-only
`git ls-files` on the application to match the service's release identity.
Metrics cover that release's last 24 hours. The command scans the last
16 MiB of the journal and checks the preceding byte for a newline.
If a truncated journal does not reach the
start of the window, the result is unverified.

Exit 0 means the report was produced. Inspect `status` for findings.
Exit 1 means the vault or diagnostic was unavailable. Exit 2 means the
arguments were invalid. Errors use fixed messages in the requested format.

## Standard backups and safe restores

Use a private archive directory. A standard backup includes wiki pages,
selected state and some raw evidence. It omits Git history and some ignored
files. The archive is unencrypted and can include the service unit and
anything written into it. Manage credentials separately. See the
[upgrade and rollback guide](upgrades.md) for encrypted backups with Git
bundles. Stop writers before taking a snapshot or restoring one and keep
the original vault until you have checked the result.

This example keeps up to two standard archives in a dedicated directory
and restores a copy to a new location.

```sh
(
  set -eu
  umask 077
  receipt=$(uv run --locked python scripts/backup_second_brain.py create \
    --root "${SECOND_BRAIN_ROOT:?set the vault path}" --output-dir "$HOME/private-backups" --keep 2)
  archive=$(printf '%s' "$receipt" | python3 -c 'import json, sys; print(json.load(sys.stdin)["archive"])')
  uv run --locked python scripts/backup_second_brain.py verify "$archive"
  uv run --locked python scripts/backup_second_brain.py restore "$archive" \
    --target-root "$HOME/restored-vault"
)
```

Creation requires an existing vault with at least one nonempty Markdown
file under `wiki/`. A newly initialized vault qualifies. Missing or empty
sources cannot replace the previous archive or trigger retention. Verification
and restore also reject empty and service-only archives.

Restore refuses an existing destination by default. Even with `--force`,
it refuses Git vaults, worktrees, files and symlinks. For an ordinary
directory, `--force` moves the entire previous directory into a private
sibling directory. Keep the returned `previous_root` path private. To roll
back, stop writers, move the restored directory aside, then move
`previous_root` back to the original destination. Check the contents before
resuming work. These retained directories are outside archive rotation.

## Project mappings and data migrations

For notes outside a vault, start with the
[read-only Markdown folder preview](markdown-preview.md). The storage
migration below changes an existing Git vault.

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

Preview the planned changes on a disposable Git vault first. Use real
directories and regular UTF-8 Markdown files. Relative paths such as
`../vault` are supported. Symlinks in directory paths,
linked pages and unreadable inputs can prevent a complete preview.

```sh
mapping="$HOME/.config/second-brain/projects.json"
uv run --locked python scripts/migrate_storage_structure.py \
  --root "$SECOND_BRAIN_ROOT" --config "$mapping"
```

The preview shows project membership counts, ambiguous matches and the
ordered batches in `plan`. Each entry gives a path, the required
`before_sha256` (`null` for a new file) and the proposed `after_sha256`.
Keep this output private. It contains paths, project names and hashes,
but omits page and policy bodies. Check the mapping and any replacement
text locally. The migration can also split oversized catalogs and build
navigation indexes. Normal server startup never runs it.

The 64-character `preview_id` is a SHA-256 digest of the following inputs.

- Project names sorted by name and each ordered alias list. The project
  name is implicit and repeated aliases keep their first position.
- The optional replacement decision under `policy`, including `path`,
  ordered `predecessors`, `title`, `scope`, `effective` (normalized ISO date)
  and `body`. It links the listed earlier decisions to their replacement.
- Every relative `wiki/**/*.md` path and its exact bytes, including line
  endings and pages the migration leaves alone.
- The plan format version, batch boundaries, change order, paths and both
  hashes for each entry. This includes the requirement that new files be absent.

JSON formatting, object key order, absolute locations, Git revision and
timestamps do not affect the ID. Duplicate JSON keys are rejected. The ID
identifies content, so double-check the destination vault.

Back up that vault and pause other writers. Run the preview there, inspect it,
then paste the reviewed ID into the separate apply command. Earlier commands
using `--apply` alone now fail. Python callers must also pass `preview_id=`.

```sh
uv run --locked python scripts/migrate_storage_structure.py \
  --root "$SECOND_BRAIN_ROOT" --config "$mapping" \
  --apply --preview-id '<reviewed 64-character preview_id>'
```

If the inputs have changed, apply refuses the approval before committing.
Run a new preview and review the differences. On success, `operations`
lists each batch's operation ID, commit and changed paths. Each operation
also records the preview ID and batch number in its private history.

The migration checks inputs again under the vault writer lock. Each batch
has its own precondition checks, journal and Git commit. A later conflict
leaves earlier commits in place. Inspect the returned receipts and resolve
any staged changes or conflicting edits. For `pending_recovery`, let normal
vault startup recover the interrupted operation before previewing again.
Keep the journal intact and always review a fresh preview before retrying.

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
