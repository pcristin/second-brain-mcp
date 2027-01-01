# Rerun a retrieval comparison

Start with [the study design](design.md) for the two workloads, split
rules, sample sizes and source for the external histories. Read the
[capability report](capabilities.md) before comparing systems.

## Quick check on one branch

Use Linux, Python 3.12, Git and uv from a clean checkout. These commands
do not require peer packages, a model, credentials or any existing notes.

```sh
uv sync --locked
work=$(mktemp -d)
.venv/bin/python -m benchmarks.retrieval.run --out "$work/smoke"
.venv/bin/python -m benchmarks.retrieval.report "$work/smoke" --verify
```

The default runs Second Brain on 30 v1 development questions. Use
`--suite development` for 120 questions about 20 v2 projects. Review
failures and fix the adapter settings there. Reserve `--suite held-out`
for a frozen configuration. Its 600 questions cover 100 other projects.
Changing `--repeats` changes the number of passes, never the sample size.
The optional `--style keywords` measures a different input strategy.

## Check retrieval before a release

CI runs one offline pass of the 120 natural development questions against
1,000 synthetic pages. It uses Second Brain's fast search with the same
index checks, restart, positive and negative controls, and scoring as the
comparison. No provider, peer packages or live vault are needed. Keep the
600 held-out questions for a separate comparison after tuning.

From the repository root, sync the locked dependencies once. Then use
Python 3.12 in that environment to reproduce the check offline.

```sh
uv sync --locked --no-install-project
work=$(mktemp -d)
.venv/bin/python scripts/eval_retrieval_regression.py > "$work/retrieval.json"
cat "$work/retrieval.json"
```

The command exits 1 on a regression or incomplete run. A result can
contain every expected page in the first five ranks and omit a quote
within the 400 characters returned per page. Read the fields separately.

| Field | How to investigate |
| --- | --- |
| `lost_pages` | Find the question ID in `diagnostics`. Compare the missing path with the top five paths in `ranks`. |
| `lost_excerpts` | If the path is in `ranks`, look for its position in `evidence_ranks`, starting at 1. An absent position means the supporting words did not fit or match. A missing page can also cost its quote. |
| `new_negative_hits` | Check which previously unanswered question now returns a result. |
| `error` | Fix a failed control, degraded request, adapter failure or input mismatch before comparing results. |

The diagnostic rows contain only fixture IDs, ranked paths and positions
where the expected quote matched. [Look up a question](#inspect-a-markdown-miss)
to see its exact supporting words in the frozen judgments.

### Review a baseline change

The [development baseline](development-baseline.json) records the input
digests, budget and exceptions by question and path. An absent page also
lacks its quote. `missing_excerpts_on_hits` lists only gaps on retrieved
pages. At [the reference revision](https://github.com/pcristin/second-brain-mcp/commit/cd7030960c22998bca95f7444febd5993dce04c6)
83 of 100 answerable questions had every page and 83 had every quote.
Both measures covered 103 of 120 individual sources. All 20 negatives
returned results. The [abstention comparison](results/abstention-1/README.md)
kept every previously retrieved development page and quote. Five negatives
stopped returning results, leaving 15 known false positives. CI now
protects each of those five abstentions independently.

Use the same committed check and baseline for both revisions. The
reference predates the check. From a clean proposed checkout, use Bash
to overlay just those two files onto a disposable export. This example
reuses the proposed environment after checking both dependency files.

```bash
(
  set -euo pipefail
  base=cd7030960c22998bca95f7444febd5993dce04c6
  check=$(git rev-parse HEAD)
  mkdir "$work/base"
  git archive "$base" | tar -x -C "$work/base"
  git archive "$check" scripts/eval_retrieval_regression.py \
    benchmarks/retrieval/development-baseline.json | tar -x -C "$work/base"
  cmp pyproject.toml "$work/base/pyproject.toml"
  cmp uv.lock "$work/base/uv.lock"
  rc=0
  .venv/bin/python -I -B "$work/base/scripts/eval_retrieval_regression.py" > "$work/base.json" || rc=$?
  .venv/bin/python -I -B - "$work/base.json" "$rc" "$(git rev-parse "$base^{commit}")" <<'PY'
import json, sys
from pathlib import Path

path, rc, commit = sys.argv[1:]
result = json.loads(Path(path).read_bytes())
historical = commit in {
    "cd7030960c22998bca95f7444febd5993dce04c6",
    "79aeac340b760164a0c6f624dad992579351eef9",
}
expected = [
    "q-0238867d1e7ca8cd", "q-19781aa45cd02f50", "q-644cf744b0dd132d",
    "q-8beedfbbb0e60c05", "q-8dcc9feb746a1537",
] if historical else []
if (result.get("error") or not result.get("observed")
        or rc != ("1" if historical else "0") or result["passed"] != (not historical)
        or result["lost_pages"] or result["lost_excerpts"]
        or sorted(result["new_negative_hits"]) != expected):
    raise SystemExit(f"Unexpected regression result. Inspect {path}")
print("Expected new negative hits", expected)
PY
)
```

The reference above and v0.9.0 should each report exactly five
`new_negative_hits` against the tighter baseline and no lost evidence.
For a later comparison set `base` to the desired parent commit and use a
fresh work directory. Other commits must pass the check. If the
dependency files differ, use separate locked environments. Compare the
`observed` objects in both results with the checked-in file. With jq installed, use
`jq '.observed' "$work/retrieval.json" > "$work/proposed.json"` and
`diff -u benchmarks/retrieval/development-baseline.json "$work/proposed.json"`.
Inspect every changed pair. New gains cannot cancel a fresh loss on a
different question or page. After confirming a repeatable improvement,
remove the corresponding exception in a reviewed PR. Explain any
intentional loss and include both sets of counts. A new corpus or
budget requires a new comparison. The check never writes the baseline.

## Install the two peers separately

The tested platform is Linux x86_64 with Python 3.12 and Node 24. Dependency
setup uses the network. Pick a new directory outside the checkout.

```sh
bash benchmarks/retrieval/tools/install "$work/tools"
```

Basic Memory has its own Python environment. The installer uses the
hash-locked requirements and wheels only. QMD uses the npm lock with
install scripts and optional packages disabled. The Linux SQLite extension
is an explicit dependency. The benchmark uses no model downloads, inference
calls or provider credits. Dependency installation time and footprint
stay outside the retrieval costs. Keep these tools out of the MCP runtime.
Each installation records the lock digests and fingerprints of installed
Python and Node package metadata. The runner compares them with the active
checkout and the installation before and after measurement. Reinstall in
a fresh directory when a lock changes. This check detects drift in package
versions. It does not authenticate every installed executable.

The Python installation reads `tools/requirements.txt` directly. To
maintain the locks, keep the peer versions in `client.PEERS` in sync
with that file and both npm manifests. The setup test checks all three
files. For a new peer comparison, regenerate the Python lock with
`uv pip compile` on Linux for Python 3.12 using the exact Basic Memory
version and `--generate-hashes`. Record a new protocol version when
changing the required peers. The original revision remains available
to verify and reproduce earlier runs.

## Full comparison

With the prerequisites installed, run this from a clean revision. The last
argument is the [pinned file](design.md#external-memory-check). Omit that
argument for the shared Markdown runs alone.

```sh
bash benchmarks/retrieval/reproduce.sh "$work/tools" "$work/full" "$work/longmemeval_s_cleaned.json"
```

The script checks Node 24 and verifies the application environment
against `uv.lock` offline. If any non-loopback interface is visible it
requires a new network namespace. A container with only loopback needs
no extra options. If the host already blocks **all network access** to
a container but exposes an interface and forbids new namespaces, pass
`--offline-container` before the tools directory. This is an assertion
by the operator. The flag skips namespace creation and cannot enforce
isolation on its own. Leave it off on an ordinary host.

The script starts each run in a clean environment and verifies the
results. The engines run in new worker processes on this machine. Avoid
other intensive jobs. The output directory must be new. A second smoke run
must reproduce all non-timing observations before the script proceeds to
the held-out natural questions, a separate keyword run and the optional
external evaluation. Startup and run costs depend on the machine. Budget
several hours for the 500 isolated histories.

For a targeted run after setup, invoke the same Python entry point in an
offline environment. For example, to compare all three systems during
development, use the following command.

```sh
.venv/bin/python -m benchmarks.retrieval.run --suite development \
  --engines second basic qmd --tools "$work/tools" --out "$work/dev"
```

The individual entry point creates clean worker homes and strips inherited
settings. Network isolation for the whole process tree comes from the
wrapper or the offline environment. Use trusted versions of the adapters
and tools. They run local code under the caller's identity.

## What runs

| Label | Library call | Indexed input and settings |
| --- | --- | --- |
| second | `Vault.recall_context` in fast mode | Rebuild the local retrieval index. Turn off provider access, recent items and semantic retrieval. |
| basic | Basic Memory 1.1.0 `SearchService.search` using FTS | Local SQLite project sync with embeddings disabled. Use one read and index task to make ingestion IDs deterministic on tied scores. |
| qmd | QMD 2.9.0 SDK `searchLex` | One local collection over `wiki/*.md`. Return the lexical order and SDK `extractSnippet`. No expansion, reranker or vectors. |

All three receive the same UTF-8 bytes, opaque relative paths, sorted write
order and fixed file timestamps. The runner checks each copy before launch
and all indexed paths and content digests before measurement. Basic Memory
may add front matter during sync in its disposable copy. Check each
searchable entity against the original body after trimming outer whitespace.
Second Brain and QMD expose per-document hashes. Missing, duplicate, stale
or extra indexed documents invalidate the run.

Each Markdown run indexes from scratch. A restart reopens the persisted
index without clearing the OS cache. The timed first search uses a known
development title. Rank one must identify its page. A separate lookup for
`zzqnonsensecontrolxqz` must be empty. Both controls precede measurement.
The repeated searches use the same long-lived processes, five seeded
permutations and rotating engine order. The edit test appends an unseen
token to a single disposable page, requests an explicit rescan and checks
rank one. Second Brain rebuilds the index. The other engines sync. Those
costs measure this update path, including the write and verification search.

Each LongMemEval-S question starts a new process per engine, a new home
and a separate index. The measured query is the first search on that
index. Setup times and disk are medians across histories. Peak memory is
the maximum worker high-water mark. No earlier query, positive control or
evidence label enters any history. Use this mode after the smoke checks.

For keywords, count how many source documents contain each case-folded
Unicode alphanumeric token of at least three characters. Pick up to two
distinct query terms with the smallest nonzero counts. Break ties and
present the selected terms in original query order. If nothing qualifies,
keep the question. The one-time shared preprocessing cost is in the
manifest. Query latency starts after this step for every engine.

## Read and verify the results

- `manifest.json` records revision and working tree state, Python and engine
  versions, machine characteristics, resource costs, settings, input and
  query fingerprints and the digest of the uncompressed measurement rows.
  Each engine's `index_sha256` hashes compact JSON of the sorted inspected
  path and content-hash pairs, including Basic Memory's documented
  whitespace handling. This records indexed content, independent of the
  physical database layout. For LongMemEval-S, hash one line per history
  in input order with the opaque question ID, a space, this index digest
  and a line feed.
  For LongMemEval-S, `shared_sessions` has one list of opaque question IDs
  per shared supporting body. The same pair can share several sessions.
  We discard the body hashes after recording these links.
- `rows.jsonl` contains an observation per engine, question and pass. Keep
  native rank order and repeated IDs. Text, answers, real filenames,
  absolute paths and error messages stay out of the records. Each rank gets
  at most 400 Unicode characters across its returned passages. Truncation
  means the adapter detected clipping. Engines can shorten excerpts internally.
- `summary.json` contains every cutoff, paired intervals and grouped results.
  `positive_requests` includes repetitions. `positives` counts distinct
  answerable questions. Quote coverage requires the literal evidence from
  **every** required page, after collapsing whitespace within each returned
  passage. Matches preserve case and require word boundaries at the
  word-character ends of the quote. The external data provides session
  judgments only.
  On LongMemEval-S, compare the temporal-reasoning category with
  `other_positives`, the 343 answerable cases in the other categories.
  The flat retriever receives the question text alone. An agent would
  also need the question date to resolve relative expressions.
  The local v2 report also groups questions by note length. On longer
  pages, early evidence means every quote ends within the first 400
  characters of its source. Late means at least one starts beyond that
  prefix. The position groups exclude negative controls.
  For histories that share evidence, `paired_by_support` repeats the
  paired analysis after grouping connected question families. This
  changes which questions are sampled together. Every question keeps
  its original weight. The primary analysis remains in `paired`.
- `report.md` gives the tables and effective command with local paths
  replaced by shell variables. Clock time includes the local JSON request,
  native retrieval, excerpt selection, serialization and response validation.
  Percentiles use nearest rank over actual attempts, including timeouts.
  Peak memory uses Linux `VmHWM` for the worker just before shutdown,
  taking the higher reading across indexing and query processes. Disk
  counts logical file bytes in the workspace after indexing, excluding the
  input directory. Both measures exclude installed packages.
- A search has a ten-second deadline. A failed search stays in the rows and
  causes a nonzero exit. A timed-out or malformed worker is stopped. Its
  remaining requests are marked unavailable and excluded from latency.
  Degraded responses retain any returned ranks. Empty failures cannot
  earn credit on negative controls.
  An ingestion or wiring failure leaves an incomplete run without a manifest.
  Diagnose the issue and start again in a fresh output directory.

Regenerate the table from the retained rows with no search dependencies.
The second command checks both the report and summary against the rows.

```sh
python3 -m benchmarks.retrieval.report "$work/full/held-out"
python3 -m benchmarks.retrieval.report "$work/full/held-out" --verify
```

The first v1 runner at `383c555` used different wording for single-pass
searches and resource costs. On that runner's measurements, `--verify`
also accepts the exact original report. Rendering or archiving the
measurements with the current code uses the clarified wording. The
measurements and scoring rules are identical.

Before publishing, inspect the raw rows and metadata for private content
and check the revision, clean tree and tool versions. The archive command
writes a verified copy with gzip-compressed JSON Lines. It checks
metadata and nested fields against the protocol and rebuilds the files
from validated records. It cannot determine whether a host string or
an allowed value is sensitive. Review those fields. Keep the original
LongMemEval-S download and every rendered history out of Git.

```sh
python3 -m benchmarks.retrieval.report "$work/full/held-out" --archive "$work/public"
```

For a repeatability check on one clean revision, run the same protocol
again in new directories. The following command checks every rank, error,
character count and evidence match in order. Elapsed time is allowed to
vary. The workload, environment, worker versions, document counts
and index digests must match. A repeat is a check
on the measurement process and adds no new questions.

```sh
python3 -m benchmarks.retrieval.report "$work/repeated/held-out" --repeat-of "$work/full/held-out"
```

## Compare a future revision

Keep the old results, run the same protocol on the new revision and compare
the paired Second Brain observations. The older run may include peers.
Choose the same suite, query style, cost budget and number of passes.

```sh
python3 -m benchmarks.retrieval.report "$work/new" --baseline "$work/previous"
```

The result reports new minus previous quality with topic-level uncertainty.
`new_misses` lists IDs with fewer fully successful passes. `recoveries`
lists improvements. When the source has passage labels, the report also
lists lost and recovered quote coverage. On absent facts it tracks changes
in clean abstentions, so a failed query cannot count as a new success.
On LongMemEval-S, `by_support` gives the sensitivity check for the same
revision comparison. A timing difference appears only for
matching, known machine characteristics, the same engine lineup and
complete timing samples. A missing CPU model or memory count disables
the timing comparison. It remains sensitive to system load.

### Inspect a Markdown miss

The runner keeps question text and evidence out of the results. Rebuild
the frozen fixture separately to look up a Markdown ID. For example,
use this v2 development ID or substitute one listed by the comparison.

```sh
python3 scripts/build_retrieval_corpus.py --version 2 "$work/inspect"
case_id=q-021e90bdd6300e7f
grep -F "$case_id" "$work/inspect/development.jsonl" "$work/inspect/held_out.jsonl" "$work/inspect/judgments.jsonl"
```

For smoke results use `--size 100` in place of `--version 2` and a fresh
directory and a smoke question ID. Match the expected paths under
`snapshot/` to the ranks in the rows. The development example above
requires one source and includes its exact supporting passage.

### Inspect a LongMemEval-S miss

External question IDs come from the [pinned download](design.md#external-memory-check).
Use the same file that produced the measurements. Replace this example
with an opaque ID from the LongMemEval-S report rows or comparison.

```sh
case_id=q-00c1b113598390ba
python3 - "$work/longmemeval_s_cleaned.json" "$case_id" <<'PY'
from pathlib import Path
import sys
from scripts.longmemeval_corpus import histories

for pages, case in histories(Path(sys.argv[1])):
    if case["id"] == sys.argv[2]:
        print(case["id"], case["category"], sorted(case["expected_paths"]))
        break
else:
    raise SystemExit("Unknown external question ID")
PY
```

Compare the printed paths with the ranks for that ID alone. The example
needs two sessions. To inspect the content locally, examine
`case["query"]`, `case["reference_date"]` and `pages[path].decode()`
inside the matching branch. Keep the dialogue and question text private.

Review misses and uncertainty before drawing conclusions. Once a
held-out example guides a ranking fix, track
it as a regression and use a fresh version for an independent comparison.
