# Shared retrieval corpus

Can a search tool find every page needed for an answer? Use v1 for a quick
installation check and **v2 for retrieval comparisons**. All local notes
are fictional. The [benchmark design](design.md) explains the sample
sizes, paired comparisons and independent LongMemEval-S check.
The [runbook](runbook.md) shows how to run a smoke test, compare
three local engines or check a new revision against saved measurements.
Read the [first comparison and inspected misses](results/baseline-1/README.md)
for the results and their limitations.
The [excerpt selection rerun](results/excerpts-1/README.md) compares
revisions on the same questions. Its [case list](results/excerpts-1/cases.csv)
tracks all 41 original evidence gaps and both new losses by question ID.
The [next excerpt comparison](results/excerpts-2/README.md) measured
the follow-up change. The [abstention comparison](results/abstention-1/README.md)
checks whether the search withholds unsupported matches while preserving
the sources for answerable questions. The [CI check](runbook.md#check-retrieval-before-a-release)
protects individual pages, quotes and abstentions on the development split.

| Workload | Pages | Development | Held out | Topics |
| --- | ---: | ---: | ---: | ---: |
| v1 smoke | 100 or 1,000 | 30 | 30 | 10 |
| v2 benchmark | 1,000 | 120 | 600 | 120 |

The optional [public history workload](design.md#external-memory-check)
has 500 questions. Run each history in its own isolated index. The result
is a separate measurement of session retrieval.

## Build and check a snapshot

Run from the repository root with Python 3.12. The builder uses the standard
library offline. Each build requires a new directory with an existing parent.

```sh
work=$(mktemp -d)
python3 scripts/build_retrieval_corpus.py --size 100 "$work/small"
python3 scripts/build_retrieval_corpus.py --size 1000 "$work/large"
python3 scripts/build_retrieval_corpus.py --size 100 --verify "$work/small"
python3 scripts/build_retrieval_corpus.py --size 1000 --verify "$work/large"
python3 scripts/build_retrieval_corpus.py --version 2 "$work/benchmark"
python3 scripts/build_retrieval_corpus.py --version 2 --verify "$work/benchmark"
python3 -m unittest tests.test_retrieval_corpus tests.test_retrieval_benchmark tests.test_longmemeval_corpus
```

The receipt gives the version, seed, size and snapshot digest. A build
checks the pinned manifest before writing and verifies every file after
writing. Verification reads the bundle without modifying it. It rejects
extra files, symbolic links, missing pages, altered judgments or changed bytes.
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
| `development.jsonl` | Develop adapters and fix settings using this split. |
| `held_out.jsonl` | Reserve this split until the adapters, budgets and settings are fixed. |
| `judgments.jsonl` | The scorer joins by question ID after retrieval. |
| `manifest.json` | The runner verifies the inputs, maps returned paths and records the snapshot digest. |

Send only the current question text to a search tool in the primary run.
Keep any keyword diagnostic separate. Keep IDs, previous
turns, date filters, category labels and judgments out of requests. Each
query file contains opaque IDs in deterministic mixed order. The splits
are public, so keeping the held-out set for evaluation depends on the
runner following this protocol.

## What counts as evidence

Each topic contributes one question in each of six categories. No topic
crosses the split. Counts below refer to the v2 benchmark. The small v1
fixture has five per category in each split.

| Category | Dev / held out | What to retrieve |
| --- | ---: | --- |
| Exact | 20 / 100 | A page whose title appears in the question. |
| Paraphrase | 20 / 100 | The reason or problem described in different words. |
| Multilingual | 20 / 100 | An English source for a French, German, Russian or Spanish question. |
| Multi-page | 20 / 100 | Both pages. Each supplies a different part of the answer. |
| Superseded | 20 / 100 | The page effective on the date in the question, which can be an older policy. |
| Unanswerable | 20 / 100 | No page answers the question. Count spurious results and abstentions separately. |

For example, the v1 Glasswing edition question needs both the print count and
the wrapping material. A hit on the dispatch page supplies only the second
fact. A Tideglass question about April sailings needs the spring timetable
even though a later one exists. The ferry bicycle note explains stowage
but gives no allowance per passenger.

Each judgment lists the required `expected_paths` relative to `snapshot/`.
Each evidence entry has a document ID, an exact quote and a half-open
UTF-8 byte range in the complete Markdown file, including the heading.
Read `raw[start_byte:end_byte].decode("utf-8")` to check the quote.
Version 2 orders evidence by document ID. A two-page judgment requires
both sources regardless of their order in the response.
Measure document coverage separately from the text visible in returned
excerpts. Never fill gaps in a returned passage from the source file.
The shared reference date is 30 September 2025. A date in a question takes
precedence. The rationale explains ambiguous revisions and negative cases.

A second review of v1 checked the judgments against both sizes. It caught a
two-part question that a single note could answer, a mismatch in the
timing of a translated question, and excerpts that omitted effective dates.
The revised questions require both facts and the dated evidence.
See the [separate capability report](capabilities.md) for scope, native
revision handling and access control.

## Reproducibility and limits

Version 2 has separate [notes](v2/notes) and [questions](v2/questions)
for ten domains, including software decisions, personal plans, design,
transport and field observations. Each domain has 12 projects with eight
core notes apiece and four extra distractors. Every question names its
project. Matching the name narrows the search to
[eight or nine pages](design.md#how-much-does-a-project-name-tell-us).
In 24 projects all eight core pages exceed the 400-character excerpt
budget. Twelve of these projects also have a short ninth page, so length
can help rule out a distractor. See the
[passage placement design](design.md#when-the-page-is-longer-than-the-excerpt).
Domain, note length, evidence position and earlier/later labels stay
in the judgments. They are unavailable to the search tools.
The [v2 checksum](v2/checksums.json) pins this independent dataset.

Version 1 remains the default for existing commands.
The [100 authored notes](v1/notes.jsonl) span ten organizations.
The larger set keeps all 100 files byte for byte and adds 30 other towns
with 30 [overlapping situations](v1/other_towns.jsonl) each. These add
vocabulary competition. Each named organization in the questions still
has ten pages at either size. The extra 900 pages use repeated templates.
Treat each five-question slice as a small sample.

Both versions use seed 2837. IDs are the first 16 hexadecimal
characters of SHA-256 over the UTF-8 string `version/seed/source-key`.
The source key comes from `note_id` for v2 notes, `key` for v1 notes
and `id` for questions. Question IDs also carry the prefix `q-`. See the
[builder](../../scripts/build_retrieval_corpus.py) for the deterministic
town variations in v1. Both versions render notes independently of
the [v1 judgments](v1/questions.jsonl) and [v2 judgments](v2/questions).

The snapshot digest covers the ordered document records in the manifest.
Sort by ID, serialize each record as compact UTF-8 JSON with sorted keys
and a trailing LF, concatenate the records, then take SHA-256. Each record
binds an ID, relative path and file SHA-256. The manifest also pins the
two query files and judgments. Its own SHA-256 must match the version's
checksum file ([v1](v1/checksums.json), [v2](v2/checksums.json)).
Use a new version for a future
change to the frozen inputs or scoring labels. Preserve the original
version so published results can be rerun.
