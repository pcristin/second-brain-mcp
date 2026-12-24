# Contributing to Second Brain

A good first change improves one part of the journey from a question to its
source. Try the [moon garden example](README.md#try-it), then follow the call
into the relevant module.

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

Pick the issue form that fits the outcome you want. For a bug, include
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

Keep reports and diagnostics local. When describing a problem publicly, include
only a minimal reproduction with synthetic data and the relevant tool versions.
