# What five search results give an agent

**25 December 2026** · [Measured revision](https://github.com/pcristin/second-brain-mcp/commit/383c5555ebd5e95f0392ac58c75cba7b62687922) · [Reproduce the comparison](#rebuild-or-rerun)

Second Brain fast recall found all required sources for **414 of 500**
answerable questions on shared notes. An agent limited to the returned
passages received every supporting quote for **373**. For **41** questions
the pages were already there, so changing which part of a page the client
reads could help even with the same ranking.

The gap between Second Brain and Basic Memory depended on the share of
dated questions. Basic Memory found both pages more often on two-page
requests and served warm searches faster. QMD's lexical search returned
results only with the shorter keyword queries on this set. In a separate
test on conversation histories, Second Brain retrieved every labeled
session for **384 of 470** answerable questions.

We measured local retrieval on **1,100 distinct evaluation questions**.
The study stops before an agent generates an answer. The two workloads
use different documents and relevance labels, so we report them separately.

## Shared Markdown

We indexed the same 1,000 notes for each engine. Of 600 held-out questions,
500 had answers and 100 asked for absent facts. **All@5** is the percentage
of answerable questions where the first five results include every required
source. **Quotes@5** requires the supporting text from every source in the
returned passages. Hit@1 gives the share with a relevant first result.
Recall@5 averages the fraction of required sources found per question.

| Local search | Hit@1 | Recall@5 | All@5 | Quotes@5 | Returned something on negatives |
| --- | ---: | ---: | ---: | ---: | ---: |
| Second Brain fast | 61.6% | 83.9% | 82.8% | 74.6% | 100/100 |
| Basic Memory FTS | 54.0% | 68.5% | 68.2% | 61.6% | 98/100 |
| QMD lexical | 0% | 0% | 0% | 0% | 0/100 |

Second Brain found a relevant page in 425 cases. It found all the pages in
414 and returned the exact supporting passages in 373. All 41 gaps between
source and quote coverage came from a group of 55 questions with at least
one supporting passage after character 400. Basic Memory found every page
for 33 of these questions. Neither engine returned every quote for any of
the 55. Both the early and late groups cover the same 20 projects.
The questions and passages differ, including five two-page questions
in the early group and 15 in the late one. This comparison cannot
isolate the effect of moving a passage.

### Why the overall gap depends on the questions

Each of the five answerable categories has one question from each of
100 projects. Entries count questions with all sources at five.

| Engine | Title | Paraphrase | Cross-language | Two pages | Dated choice |
| --- | ---: | ---: | ---: | ---: | ---: |
| Second Brain | 100 | 75 | 62 | 89 | 88 |
| Basic Memory | 100 | 78 | 66 | 97 | 0 |
| QMD | 0 | 0 | 0 | 0 | 0 |

The full-question gap between Second Brain and Basic Memory was **+14.6
percentage points** in All@5, with a paired 95% interval of +11.6 to +17.6.
That comparison gives dated questions a 20% weight. In a post-run check
we set them aside. Basic Memory then found all sources on 341 of 400
(85.25%) and Second Brain on 326 (81.5%). This smaller difference is
uncertain. The paired interval for Second Brain minus Basic Memory
extended from −7.75 to 0 points. Removing any one of the ten topic
domains while retaining all categories left Second Brain ahead by
13.8 to 15.1 points.

Basic Memory's [relaxed search rule](https://github.com/basicmachines-co/basic-memory/blob/v1.1.0/src/basic_memory/repository/search_query.py#L313-L363)
blocks a broader retry when a query contains a numeric token. We checked
the [retry condition](https://github.com/basicmachines-co/basic-memory/blob/v1.1.0/src/basic_memory/services/search_service.py#L280-L299)
on all 600 original questions. The 100 dated questions and two negatives
were ineligible. These were exactly the 102 questions that returned
nothing. This does not tell us how a different retry rule would perform.

QMD's [lexical parser](https://github.com/tobi/qmd/blob/v2.9.0/src/store.ts#L5260-L5261)
requires all positive terms to match. It passed the known-title control
but returned nothing for any full Markdown question. That makes the
zero false-positive count uninformative on its own.

### A separate keyword diagnostic

For the same 600 questions, we selected up to two terms per question with
the lowest positive document frequencies. Every engine received the same
terms. No labels or engine feedback informed the choice. Preparing this
input took 24.7 ms once outside the query timings.

| Engine | All@5 | Quotes@5 | Both pages, out of 100 | Returned something on negatives |
| --- | ---: | ---: | ---: | ---: |
| Second Brain | 53.0% | 48.2% | 36 | 100/100 |
| Basic Memory | 25.4% | 23.0% | 1 | 26/100 |
| QMD | 27.8% | 26.6% | 2 | 33/100 |

Shortening the query helped QMD find all required pages on 139 questions.
It also removed information. For instance, Basic Memory retrieved both pages
on 97 two-page requests with full questions and on one with keywords.
These extra searches add no independent questions.

### What a miss looks like

For each pattern we took the first matching opaque question ID in sorted
order. We reopened disposable indexes and checked the returned text against
the recorded ranks and quote matches.

- **Right page, missing text** (`q-0081dca521d55dc8`). The question asks where
  the first open water appeared. Second Brain and Basic Memory both put
  *Latchmere on the thaw* first. Both excerpts end at the footbridge.
  The sentence locating the opening at the mouth of the
  inlet begins at character 452 in the Markdown.
- **One source short** (`q-00cc932e3cd6cfdc`). The Sundial Rooms question
  asks how to start a caption and how long it can be. Second Brain's
  first result describes fixed case labels. Rank two says to lead with
  the everyday name. The page with the 35-word limit is absent from all
  five results. A longer excerpt from those results cannot supply it.
- **Query wording** (`q-009354859e8a5a94`). A Spanish question asks what
  a raised hand means at Downbeat Yard. QMD returned nothing on the full
  question. With `downbeat yard`, the third result supplied the instruction
  to keep playing at half volume.

## Conversation histories

[LongMemEval-S](../../design.md#external-memory-check) supplies 500 histories,
23,867 dated sessions and 246,750 turns. Each engine built a new index
for every question, with 38 to 62 sessions in each. This track has 890
labeled supporting sessions for 470 answerable questions. The other 30
ask for absent facts. There are no passage scores for this track.

| Engine | Any source at five | All sources at five | Temporal, all | Other positives, all | Returned something on negatives |
| --- | ---: | ---: | ---: | ---: | ---: |
| Second Brain | 452/470 | 384/470 (81.7%) | 98/127 | 286/343 | 30/30 |
| Basic Memory | 432/470 | 345/470 (73.4%) | 91/127 | 254/343 | 28/30 |
| QMD | 71/470 | 38/470 (8.1%) | 0/127 | 38/343 | 2/30 |

The gap between Second Brain and Basic Memory was **+8.3 percentage
points**. The paired 95% interval was +4.7 to +11.9 points across 470
answerable families. We found 31 supporting session bodies that appeared
twice, linking 18 pairs of questions. Grouping those pairs together
gave 452 groups and an interval of +4.5 to +11.9 points. Distractors
and recurring phrasing can still create dependencies.

Questions that need many sources deserve separate attention. Second Brain
retrieved all sources for 161 of 170 single-session questions and 200 of
229 requiring two sessions. On the 71 needing three or more, it found at
least one relevant session 67 times and all required sessions 23 times.
Three questions require six sessions. They stay in the denominator,
so the ceiling is 467 of 470.

We followed the authors' [flat retrieval input](https://github.com/xiaowu0162/LongMemEval/blob/main/src/retrieval/run_retrieval.py#L254-L275).
Search receives the original question. The reader would get the question
date separately. Relative time phrases may therefore lack context. The
temporal slice cannot establish correct date reasoning. These session
scores cannot be compared directly with published answer accuracy.

## Time and resources

The full run took 1 h 56 min on a Linux x86-64 virtual machine with four
QEMU virtual CPUs (8.2.0), 7,941 MiB RAM and kernel 6.8.0-155-generic.
Python was 3.12.3, Node 24.24.0, uv 0.11.18 and npm 11.19.1. A separate
fresh installation of both peers took 10.13 s on this host. The installed
Python environment used 359.6 MiB and Node dependencies 185.9 MiB in
logical file bytes, excluding download caches. No models were downloaded.

### Shared notes, full questions

| Engine | Startup | Fresh index | Restart | First search | Warm p50 / p95 | Edit visible | Peak worker | Extra disk |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Second Brain | 0.58 s | 5.32 s | 0.59 s | 68.95 ms | 49.78 / 62.30 ms | 4.95 s | 64.1 MiB | 4.3 MiB |
| Basic Memory | 5.37 s | 91.07 s | 4.18 s | 34.00 ms | 8.47 / 13.34 ms | 0.95 s | 187.2 MiB | 11.6 MiB |
| QMD | 0.16 s | 1.04 s | 0.14 s | 6.65 ms | 1.94 / 3.17 ms | 0.10 s | 154.9 MiB | 3.8 MiB |

Startup, indexing, restart, the first search for a known title and the
edit check are single observations. The restart reopened a persisted
index with the OS page cache intact. Each warm column covers 3,000
requests per engine across five seeded shuffles with rotating engine order.
The edit check includes writing a change, explicitly rebuilding Second
Brain's index or syncing the other two, and finding the edit at rank one.

### Isolated histories

| Engine | Median startup | Median index | First search p50 / p95 | Peak worker | Median extra disk |
| --- | ---: | ---: | ---: | ---: | ---: |
| Second Brain | 0.52 s | 0.71 s | 88.41 / 107.43 ms | 53.4 MiB | 3.1 MiB |
| Basic Memory | 4.86 s | 5.47 s | 51.84 / 165.70 ms | 171.8 MiB | 10.2 MiB |
| QMD | 0.14 s | 0.11 s | 3.85 / 6.91 ms | 80.2 MiB | 1.9 MiB |

These are first searches after indexing, one per history and engine.
QMD returned results on only 79 of the 500 searches. An empty response
can be cheap. Compare latency alongside coverage.

Both tables measure client wall time over local standard input and output,
including excerpt handling and response validation. Peak memory is the
largest worker high-water mark. Extra disk excludes source notes and
installed software. System load, storage and cache state can change these
costs.

## Reading the evidence

The [design](../../design.md) and [runbook](../../runbook.md) were fixed
before evaluating the held-out questions. Second Brain 0.9.0 used fast
recall with recent items, semantic search and providers disabled. Basic
Memory 1.1.0 used SQLite full-text search with one read and index task.
QMD 2.9.0 used `searchLex` and its SDK snippet extractor. There were no
model calls or provider charges. Hybrid search, rerankers, remote MCP
latency and the [separate capability checks](../../capabilities.md) remain
unmeasured.

Each engine received the same Markdown and paths, one query at a time.
The runner checked every indexed file against the input, allowing Basic
Memory to trim outer whitespace. Each of five native ranks could supply
up to 400 Unicode characters. Duplicates cost a slot, and the scorer
never reopened a page to add text. It matched literal quotes within
passages, respecting case and word boundaries after collapsing whitespace.
On 48 conversation searches Basic Memory returned a repeated path.
A relevant document earns credit only once.

Every result on an absent fact counts as a false positive, including a
related page. A clean empty response counts as an abstention. A failed
empty response would be inconclusive. This measures search behavior.
A reader might correctly decline to answer even after seeing a related
page.

### How much data is enough?

The Markdown set is AI-authored fiction with separate review. Each
question names its project. Identifying the project perfectly and picking
five matching pages at random would already give
[54.57% All@5](../../design.md#how-much-does-a-project-name-tell-us).
The public holdout uses 100 projects distinct from the 20 used for 120
development questions. Unnamed projects, different languages and longer
notes may behave differently.

The 95% bootstrap intervals use 2,000 draws with seed 2837. Each draw
resamples whole projects or question families, keeping engines and
repetitions together. A single miss now moves a Markdown category by
one percentage point. Even so, a rate near 50% based on 100 independent
observations has a rough 95% margin of 9.8 points. Treat individual slices as
descriptive. Intervals capture variation across these groups and leave
label errors and differences between real users unquantified.

The standard deviation of the 100 project-level differences in All@5
between Second Brain and Basic Memory was 0.1553 in this run.
With five answerable questions per project and similar variation, the
[planning calculation](../../design.md#how-many-questions-are-enough)
suggests about 103 independent projects for a three-point interval
half-width. Re-estimate this from development data for a different
comparison and fix the size before running it.

## Rebuild or rerun

From the repository root, Python 3.12 can verify these artifacts without
a vault, a network connection or a peer installation. The tests regenerate
the summaries and tables and verify digests and distinct question counts.

```sh
python3 -m unittest tests.test_retrieval_results
```

| Run | Recorded observations | Details | Downloadable rows |
| --- | ---: | --- | --- |
| Fresh smoke A | 450 | [Report](smoke-a/report.md) · [Settings](smoke-a/manifest.json) | [gzip](smoke-a/rows.jsonl.gz) |
| Fresh smoke B | 450 | [Report](smoke-b/report.md) · [Settings](smoke-b/manifest.json) | [gzip](smoke-b/rows.jsonl.gz) |
| Shared notes | 9,000 | [Report](held-out/report.md) · [Settings](held-out/manifest.json) | [gzip](held-out/rows.jsonl.gz) |
| Same questions as keywords | 9,000 | [Report](keywords/report.md) · [Settings](keywords/manifest.json) | [gzip](keywords/rows.jsonl.gz) |
| Isolated histories | 1,500 | [Report](longmemeval/report.md) · [Settings](longmemeval/manifest.json) | [gzip](longmemeval/rows.jsonl.gz) |

The two smoke runs agreed on all 450 observations apart from timing. Across
all five runs, the 20,400 rows contained no search errors or timeouts.
Ranking and evidence matches stayed fixed across the five Markdown passes.
A separate clean installation reproduced all 18,000 observations from
the two held-out Markdown runs apart from timing. These repeats are
excluded from the table.

The published LongMemEval-S report clarifies the single pass and the
maximum memory reading. Its rows, manifest and numerical summary are
unchanged. This checkout can verify the measured revision's original
wording and regenerate the published version from those measurements.

Each folder also contains `summary.json` with unrounded metrics at
1, 3 and 5 by engine, question type and available slices. The rows carry
opaque IDs, ranks, matches, timings and status. Recreate the input to
[inspect a miss](../../runbook.md#inspect-a-markdown-miss). Queries,
answers, snippets and conversations stay out of the rows.

For a fresh measurement, use a separate clean checkout at
[`383c555`](https://github.com/pcristin/second-brain-mcp/commit/383c5555ebd5e95f0392ac58c75cba7b62687922)
on the [tested platform](../../runbook.md#install-the-two-peers-separately).
First run the [pinned download and input check](../../design.md#external-memory-check)
to create `$work`. Keep that same directory for the following commands.

```sh
uv sync --locked
bash benchmarks/retrieval/tools/install "$work/tools"
bash benchmarks/retrieval/reproduce.sh "$work/tools" "$work/full" "$work/longmemeval_s_cleaned.json"
```

For a change to Second Brain, first run the [quick check](../../runbook.md#quick-check-on-one-branch)
and tune on `--suite development`. Freeze the change, then use this
comparison from the new checkout to list lost and recovered cases.
It needs no peer installation.

```sh
work=$(mktemp -d)
.venv/bin/python -m benchmarks.retrieval.run --suite held-out --out "$work/new"
.venv/bin/python -m benchmarks.retrieval.report "$work/new" \
  --baseline benchmarks/retrieval/results/baseline-1/held-out
```

Look at which questions changed and how much uncertainty remains. Compare
latency only under matching conditions. Keep a miss used to guide a fix
as a regression case. Reserve fresh topics for the next independent
evaluation.

Keep this baseline unchanged. If peer pins, scoring or inputs change,
retain a verifier that understands the `retrieval-comparison-v1` records
and publish a separate baseline for the new protocol. The offline tests
check that the original reports still rebuild.
