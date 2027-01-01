# Contributing to Second Brain

A good first change improves one part of the journey from a question to its
source. Try the [moon garden example](README.md#try-it), then follow the call
into the relevant module.

For a suspected vulnerability or accidental disclosure, follow the
[private reporting instructions](SECURITY.md). Issues and PRs are public.

## Good first contributions

- **Docs** · Add a Moon Garden example to the [retrieval guide](docs/retrieval-metrics.md)
  showing how a relevant result can omit the expected phrase. Give the
  expected hit and excerpt scores without changing the scorer.
- **Accessibility** · Add print rules to the [viewer stylesheet](second_brain_mcp/viewer.css).
  In print preview, check that the Moon Garden decision and its source
  remain legible without the navigation controls. Leave the screen layout
  and read permissions unchanged.

## Find your way around

| Area | Starting point |
| --- | --- |
| HTTP transport, authentication and server settings | [native_server.py](second_brain_mcp/native_server.py) |
| Vault operations | [vault.py](second_brain_mcp/vault.py) |
| Note creation and commit receipts | [memory_save.py](second_brain_mcp/memory_save.py) |
| Context retrieval | [recall_service.py](second_brain_mcp/recall_service.py) |
| Page metadata and indexing | [schema.md](schema.md) |
| Wiki search, navigation and citation viewer | [view_wiki.py](scripts/view_wiki.py) |
| Synthetic evaluation cases | [tests/evals](tests/evals/) |
| Shared Markdown benchmark and held-out questions | [Retrieval corpus](benchmarks/retrieval/README.md) |

## Propose a change

All changes to `main` go through a pull request, including changes from
maintainers. Fork the repository if you need a place to push your branch.
Start from the latest upstream `main` and keep each branch focused on one
change.

1. Create a topic branch, for example `git switch -c fix/recall-timeout`.
2. Make the change and run the relevant tests below. Include a synthetic
   example that someone else can reproduce.
3. Review the diff and commit history for private data, then push the
   topic branch to your fork or the project repository.
4. Open a pull request targeting `main`. Explain the problem, the expected
   behavior and how you tested it. Link a related issue if one exists.

Both **Gitleaks** and **Release checks** must pass before merging. If
`main` advances, update your branch and let CI check the new result.
Make review changes on the same branch so the discussion stays together.

### Example of a focused fix

A client loses its connection after a successful save and retries the
request. The user expects a single note. In a new disposable Git vault
with writes enabled, call `save_memory` twice in succession with these
same arguments.

```json
{
  "title": "Moon garden markers",
  "page_type": "decision",
  "content": "Use triangular markers for moonflowers."
}
```

Check that the first receipt has `commit.committed=true`. The second
should have `duplicate_of` equal to the first receipt's `path` and
`commit.committed=false`. Verify that the vault has one decision page.
Changes to search ranking belong in a separate PR.

## Test a change

Use Python 3.12, Git and uv. Work in a fresh clone without credentials or
an existing vault in the environment. The suite uses temporary directories,
Git repositories, GnuPG and loopback sockets.

```sh
uv sync --locked --no-install-project
uv run --locked python -m unittest discover -s tests
```

If you change the optional messaging adapter, run its Node.js tests as well.

```sh
node deploy/openclaw-native-drafts.test.mjs
```

For changes to the wiki viewer, also run the browser test with Node.js,
npm and Chrome or Chromium. It looks for `google-chrome`, `chromium` or
`chromium-browser` on your PATH. To use another location, set `CHROME_PATH`
to the browser executable. Only the test uses Playwright.

```sh
npm ci --prefix tests/browser --ignore-scripts --no-audit --no-fund
python3 tests/browser/wiki_viewer.py
python3 tests/browser/browse_viewer.py
```

This launches the demo and a temporary scoped citation, checks the source
in the browser and verifies that restarting invalidates the old access code.
The browse test navigates nested folders and dates, follows a decision to its
evidence, checks ambiguous links, keyboard focus, pagination, high contrast
and touch layouts, then edits a disposable page to exercise recovery.

The two hosted checks also use Chrome. The first needs nginx and OpenSSL.
The second requires a local Docker Engine and Compose 2.24.4 or newer.
Both use disposable certificates, a generated key and loopback HTTPS.

```sh
python3 tests/browser/hosted_viewer.py
python3 tests/browser/compose_viewer.py
```

After committing, run the release checks. The verifier exports the selected
commit into a temporary directory, installs the locked dependencies and runs
the test suite and evaluations. Uncommitted changes are outside that export.

```sh
uv run --locked python scripts/verify_release_candidate.py --revision HEAD
```

The production smoke script requires a service you control and can use
provider-backed retrieval. The local release checks work with synthetic data.
Before proposing a release, [prepare a private candidate](docs/upgrades.md#prepare-a-release).
The command rehearses upgrade and rollback, reruns the checks on the
selected revision and builds a source archive with checksums. Get explicit
maintainer approval for the tag and full SHA before creating a tag or
publishing a release.

### Read retrieval scores

Run `uv run --locked python scripts/eval_recall.py` or
`uv run --locked python scripts/eval_semantic.py --mode fixture`.
Both report version 2 of the [retrieval metrics](docs/retrieval-metrics.md).
If only one of two required pages appears in five results, Hit@5 is 1,
Recall@5 is 0.5 and coverage at five is 0. Check `passed` for the release
decision across all runs.

When changing search or snippets, use the
[retrieval runbook](benchmarks/retrieval/runbook.md) to check the current
branch and inspect any lost sources or supporting passages. Use the
development split while tuning. CI runs the [offline development check](benchmarks/retrieval/runbook.md#check-retrieval-before-a-release)
on every release candidate. Rerun it with
`uv run --locked python scripts/eval_retrieval_regression.py`. Each
failure identifies a lost source or supporting quote, a new result on an
unanswerable question, or a problem with the run. The optional peer
libraries install separately and are unnecessary for this check.

### Measure worker CPU and server memory

Use the same machine, locked environment and scripts for both revisions.
Copy the two benchmark scripts into the older checkout if it predates them.
Run one process at a time. Both scripts create a disposable wiki.

```sh
.venv/bin/python scripts/benchmark_triage_worker.py --pages 2000 --rounds 7
.venv/bin/python scripts/benchmark_mcp_memory.py --pages 2000
```

The worker reports CPU time including Git subprocesses for a new 25-page
batch, the median for repeated checks of that completed batch and the mean
cost of five empty polls. It verifies the queue stays empty. These timings
exclude the worker's sleep intervals.

The Linux memory benchmark creates the MCP app, builds the search index and
checks a local lookup. The default run measures the app without loading
models. For the full comparison, install the `local-rerank` extra and point
`SECOND_BRAIN_LOCAL_RERANK_DIR`, `SECOND_BRAIN_LOCAL_READER_DIR`,
`SECOND_BRAIN_LOCAL_SEARCH_DIR` and `SECOND_BRAIN_LOCAL_TRANSLATION_DIR`
at the four pinned model bundles. Allow several GiB of free memory.

```sh
.venv/bin/python scripts/benchmark_mcp_memory.py --pages 2000 --models
```

Repeat in fresh processes. Compare warm resident memory (`warm_mib`), model
load time and median inference time. Check that the output digests match
on the same hardware. The script starts no HTTP listener and downloads
no models. Peak process RSS excludes some system memory such as file cache.

## Continuous integration

[CI](.github/workflows/ci.yml) runs on pull requests, pushes to `main` and
manual runs from the Actions tab. It verifies the checked-out commit (the
proposed merge on a pull request), runs the Node.js adapter tests and checks
the disposable agent demo. Chrome tests exercise the local viewer, an HTTPS
site using nginx and OpenSSL, and a fresh Caddy installation with Docker
Engine and Compose 2.24.4 or newer. The hosted tests use local certificates
and the Compose test verifies that the running wiki mount is read-only.
A separate job scans the checkout and full Git history with Gitleaks. Both
jobs have read-only access and require no vault, provider keys or live service.

## Issues and review

Pick the [issue form](https://github.com/pcristin/second-brain-mcp/issues/new/choose)
that fits the outcome you want. For a bug, include
steps, expected behavior and the actual result. For a feature, show who
needs it and give one example of success. For maintenance, define the
boundary of the change and a repeatable check. A small, self-contained
fix can go straight to a pull request without a linked issue.

The **PR description** check looks for answers under **What changes and
why**, **How to verify** and **Privacy and compatibility**, plus the two
privacy checkboxes. Its suggestions appear in the Actions summary. Edit
the description to rerun this check without pushing another commit. It
is advisory. Reviewers assess the evidence and scope, including the
[project review rules](AGENTS.md#code-review-rules).

## Before opening a pull request

- Describe the behavior you changed and a small example that exercises it.
- Add a regression test for a bug or a representative case for a new feature.
- Invent fixture content from scratch. Check names, dates, schedules and
  filenames as carefully as credentials. Leave private data and host settings
  outside the checkout.
- Inspect `git diff --cached` before committing. Review the commits you plan
  to share and scan both the checkout and history with
  [Gitleaks](https://github.com/gitleaks/gitleaks).

```sh
gitleaks dir --redact .
gitleaks git --redact --log-opts="--all --full-history --root" .
```

Keep full reports and diagnostics local. When describing a problem publicly,
include a minimal reproduction with synthetic data and the relevant tool
versions. For setup or indexing, you can include the relevant codes from the
[offline diagnostic](docs/configuration.md#share-a-setup-diagnostic).
