# Shared retrieval corpus

Can a search tool find every page needed for an answer? Version 1 pairs
the same 60 questions with a 100-page smoke test and a 1,000-page comparison
set. Every note is fictional. This is a test workload. It contains no
performance results or release thresholds.

## Build and check a snapshot

Run from the repository root with Python 3.12. The builder uses the standard
library offline. Each build requires a new directory with an existing parent.

```sh
work=$(mktemp -d)
python3 scripts/build_retrieval_corpus.py --size 100 "$work/small"
python3 scripts/build_retrieval_corpus.py --size 1000 "$work/large"
python3 scripts/build_retrieval_corpus.py --size 100 --verify "$work/small"
python3 scripts/build_retrieval_corpus.py --size 1000 --verify "$work/large"
python3 -m unittest tests.test_retrieval_corpus
```

The receipt gives the version, seed, size and snapshot digest. A build
checks the pinned manifest before writing and verifies every file after
writing. Verification reads the bundle without modifying it. Extra files,
links, missing pages, altered judgments or changed bytes fail verification.
After an interruption, use a fresh directory. The builder never replaces
an existing output.

**Only index the Markdown under `snapshot/wiki/`.** Keep the original
bundle unchanged. Give each tool a new copy of that directory with identical
relative paths and bytes. For a tool expecting a vault, make `wiki/` the
only input folder under its own vault root. Keep generated databases,
caches and exports outside the input folder. Check every input path and
digest against the manifest before indexing, then compare the indexed IDs
with the manifest. An incomplete index invalidates a run.

| Bundle entry | Who reads it |
| --- | --- |
| `snapshot/wiki/<id>.md` | Every indexer sees the same title and body, with no special front matter. |
| `development.jsonl` | The runner can use these 30 queries while developing adapters. |
| `held_out.jsonl` | Reserve these 30 queries until the adapters, budgets and settings are fixed. |
| `judgments.jsonl` | The scorer joins by question ID after retrieval. |
| `manifest.json` | The runner verifies the inputs, maps returned paths and records the snapshot digest. |

Send only the current query string to a search tool. Keep IDs, previous
turns, date filters, category labels and judgments out of requests. Each
query file contains opaque IDs in deterministic mixed order. The splits
are public, so keeping the held-out set for evaluation depends on the
runner following this protocol.

## What counts as evidence

Five topics belong to each split. Each topic contributes one question in
each of six categories. No topic crosses the split.

| Category | Per split | What to retrieve |
| --- | ---: | --- |
| Exact | 5 | A page whose title appears in the question. |
| Paraphrase | 5 | The reason or problem described in different words. |
| Multilingual | 5 | An English source for a French, German, Russian or Spanish question. |
| Multi-page | 5 | Both pages. Each supplies a different part of the answer. |
| Superseded | 5 | The page effective on the date in the question, which can be an older policy. |
| Unanswerable | 5 | No page answers the question. Count spurious results and abstentions separately. |

For example, the Glasswing edition question needs both the print count and
the wrapping material. A hit on the dispatch page supplies only the second
fact. A Tideglass question about April sailings needs the spring timetable
even though a later one exists. The ferry bicycle note explains stowage
but gives no allowance per passenger.

Each judgment lists the required `expected_paths` relative to `snapshot/`.
Each evidence entry has a document ID, an exact quote and a half-open
UTF-8 byte range in the complete Markdown file, including the heading.
Read `raw[start_byte:end_byte].decode("utf-8")` to check the quote.
Measure document coverage separately from the text visible in returned
excerpts. Never fill gaps in a returned passage from the source file.
The shared reference date is 30 September 2025. A date in a question takes
precedence. The rationale explains ambiguous revisions and negative cases.

A second review checked the judgments against both sizes. It caught a
two-part question that a single note could answer, a mismatch in the
timing of a translated question, and excerpts that omitted effective dates.
The revised questions require both facts and the dated evidence.
See the [separate capability report](capabilities.md) for scope, native
revision handling and access control.

## Reproducibility and limits

The [100 authored notes](v1/notes.jsonl) span ten organizations.
The larger set keeps all 100 files byte for byte and adds 30 other towns
with 30 [overlapping situations](v1/other_towns.jsonl) each. These add
vocabulary competition. Each named organization in the questions still
has ten pages at either size. The extra 900 pages use repeated templates.
Treat each five-question slice as a small sample.

Generator version 1 uses seed 2837. IDs are the first 16 hexadecimal
characters of SHA-256 over the UTF-8 string `version/seed/source-key`.
Question IDs also carry the prefix `q-`. See the
[builder](../../scripts/build_retrieval_corpus.py) for the deterministic
town variations. It renders the notes independently of the
[question and evidence file](v1/questions.jsonl).

The snapshot digest covers the ordered document records in the manifest.
Sort by ID, serialize each record as compact UTF-8 JSON with sorted keys
and a trailing LF, concatenate the records, then take SHA-256. Each record
binds an ID, relative path and file SHA-256. The manifest also pins the
two query files and judgments. Its own SHA-256 must match
[checksums.json](v1/checksums.json). Use a new version for a future
change to the frozen inputs or scoring labels. Preserve the original
version so published results can be rerun.
