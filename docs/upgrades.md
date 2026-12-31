# Upgrade and roll back a vault

Back up the application and the vault independently. Rehearse on a copy before
you point any service at the new version. Keep the old installation, the
original data and the key until you have verified recovery.

## What survives

| Recovery source | What it gives you | What else you need |
| --- | --- | --- |
| Vault Git history | Committed Markdown, tracked files and their history. The application has its own repository. | Ignored files, local edits, task state, Git configuration and credentials. |
| [Standard archive](configuration.md#standard-backups-and-safe-restores) | Current wiki, reviews, templates, selected root files, replay evidence, selected referenced originals and the databases below when present. | Git history, other originals and ignored files such as `raw/private/marker.txt`. The archive is **plaintext**. |
| [Encrypted snapshot](../second_brain_mcp/private_backup.py) | Current wiki, reviews, templates, the regular files under `raw/` including that marker, other allowlisted files and the databases below. With `--application-root`, also the two Git histories reachable from HEAD. | The separate key, external settings and anything outside the allowlist. The bundles omit Git configuration, other refs and uncommitted changes. |
| Rebuild from the restored wiki | Local search documents and chunks via `rebuild_retrieval_index`. | Rebuilding embeddings may require the original model or a paid provider call. A rebuild cannot recreate task history or missing originals. |

Both archives snapshot `tasks.sqlite3` (including personal records),
`triage.sqlite3` and `attributed-captures.sqlite3` in `.second-brain-state/`
and `.second-brain-cache/retrieval.sqlite3` when present. Inventory other
state separately. A restored directory is a snapshot, without a working
Git repository. A recorded commit ID alone cannot restore that repository.

Protect **all** archives, receipts, extracted directories and histories.
The standard manifest records paths and environment variable names. The
standard command can include an installed service unit, including inline
secrets. The encrypted archive can contain sensitive originals and deleted
content in Git history. Store service configuration, project mappings,
provider credentials and OAuth state privately outside both repositories.
Keep the owner-only backup key separately from the archives, including an
independent recovery copy. Test that copy before relying on it.

## Rehearse with invented data

Use a trusted, full Git checkout on Linux with Python 3.12, uv, Git and
GnuPG. Sync the locked dependencies before going offline. From the
application checkout run the following.

```sh
uv sync --locked --no-install-project
unshare --user --map-root-user --net .venv/bin/python -I -B tests/upgrade/rehearse.py
```

If namespaces are unavailable, run the Python command in an offline
container. This optional [test](../tests/upgrade/rehearse.py) needs Git
history beyond the clean export used by the release checks. It uses
committed HEAD and a pinned earlier application,
`182834f75541e3b28420fd7642690d45d488b91e`. It stops if the two dependency
manifests differ between commits. Use separate locked environments to test
a dependency change.

1. The old version initializes a separate Git vault, commits a source and
   decision, creates a standalone task and writes an ignored marker. It
   makes both backups with disposable settings and a new key.
2. A standard restore verifies the open task and both pages against the
   original Git blobs with digest-pinned reads. It checks for the expected
   absence of Git and the marker.
3. The candidate opens a fresh copy built from the encrypted snapshot and
   memory bundle. It rebuilds search, checks the history, marker, task,
   decision and cited source, recalls the decision, commits a new note
   and completes the task.
4. A second decryption and both bundles recover the old application and
   vault elsewhere. The old application checks the original evidence. The
   later note and completed task remain only on the upgraded copy. Success
   ends with `Later changes remain on the upgraded copy only.` The temporary
   directories are removed on exit.

## Before switching a real installation

1. Pause writers, workers and timers and finish any pending recovery.
   Record both Git HEADs, local changes and ignored inputs. Pick an open
   task, an ignored file, a decision and a cited source. Record the task
   ID, version and status, file digests and exact citation privately.
   Check [OAuth status](configuration.md#checking-an-oauth-connection).
   Disconnect clients and stop the server before taking snapshots.
   Even a read-only server can update state.
2. Use a dedicated private destination for each backup run. Both backup
   commands can prune older archives in their output directory. Follow the
   [standard restore check](configuration.md#standard-backups-and-safe-restores)
   and test the encrypted backup below. Keep independent copies off the host.
3. Use a clean application checkout and full Git histories. From the
   **old application**, set `SECOND_BRAIN_ROOT` to the vault, `BACKUP_PARENT`
   to an existing private directory outside both repositories, and
   `BACKUP_KEY` to the separate key file. For a new key only, run
   `uv run --locked python scripts/private_backup_second_brain.py init-key --key "${BACKUP_KEY:?}"`
   once. Preserve older keys for their archives.

```sh
(
  set -eu
  umask 077
  run=$(mktemp -d "${BACKUP_PARENT:?}/upgrade.XXXXXXXX")
  uv run --locked python scripts/private_backup_second_brain.py create \
    --root "${SECOND_BRAIN_ROOT:?}" --application-root "$PWD" \
    --output-dir "$run/archives" --key "${BACKUP_KEY:?}" > "$run/receipt.json"
  archive=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["archive"])' < "$run/receipt.json")
  uv run --locked python scripts/private_backup_second_brain.py restore \
    --archive "$run/archives/$archive" --key "$BACKUP_KEY" --root "$run/snapshot"
  printf 'Private recovery directory %s\n' "$run"
)
```

Inspect `snapshot/recovery/repositories.json` against your recorded commits.
In separate new directories, initialize Git, verify each bundle with
`git bundle verify`, fetch its `HEAD` and compare `git rev-parse FETCH_HEAD`
to the recorded ID before checkout. Run `git fsck --full --strict` and
check the history. Use the application bundle for a detached checkout and
the memories bundle for a new vault branch. Restore local Git identity
before writes. Keep the recovery files outside the active vault.

Compare the snapshot to the recovered vault before bringing over any state.
Reconcile uncommitted edits, deletions and extra originals explicitly.
For a clean fixture the test copies the ignored state, cache and raw data.
Never blindly overlay a live tree. Repeat the evidence checks on the copy.

## Switch or roll back

Install the selected application commit separately with its own locked
environment. Review the release's migration requirements. Normal startup
does not run the [storage migration](configuration.md#project-mappings-and-data-migrations).
Test any required changes on the copy first. Check startup, search, pinned
reads, task state and access restrictions before reconnecting clients.
Preserve the current OAuth database and HTTPS origin. Check grants and
refresh cached tool definitions after the switch. Resume workers and writes
only once the checks pass.

On failure, stop access and preserve the upgraded state and all later writes.
If the old application can still read the current formats and enforce the
same access policy, switch the application back and repeat the checks.
For incompatible state, restore the matched pre-upgrade snapshot and Git
histories elsewhere. Reconcile later changes before switching paths.
Reverting the snapshot alone loses those changes. Keep clients disconnected
when the old version lacks their project restrictions. Never roll back
revocations by silently restoring older OAuth state.

## Prepare a release

Keep a private draft with the full candidate SHA, changes since the prior
commit, tested runtimes and [client coverage](client-compatibility.md),
migration and rollback requirements, remaining risks and links to passing
[release checks](../CONTRIBUTING.md#test-a-change), secret scan and rehearsal
evidence. Recheck the exact merged commit if it changes. Obtain explicit
maintainer approval for that revision before creating a tag or publishing
a release.
