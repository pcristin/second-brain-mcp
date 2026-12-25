# Finding the supporting passage in a long note

In the [first comparison](../baseline-1/README.md), Second Brain found
all the right pages but missed a supporting quote on 41 questions. The
new excerpts recovered **31 of those 41**. Ten remained incomplete and
two other questions lost a required quote, a net gain of **29 questions**.
Complete quote coverage rose from 373/500 (74.6%) to 402/500 (80.4%).
The change was +5.8 percentage points, with a paired 95% interval of
+3.2 to +8.6 points from 2,000 bootstrap draws over 100 projects.

## What changed for a reader

The benchmark reads up to 400 Unicode characters per result at ranks 1–5.
The [selector](https://github.com/pcristin/second-brain-mcp/blob/0df13ad6bea8a457152229348112fc8df94045ec/second_brain_mcp/recall_projection.py)
now looks for nearby question words after ranking and verification.
It can skip introductory text and shows a continuous passage with room
for conditions around the match. The [offset and truncation fields](../../../../docs/retrieval-metrics.md#what-a-recommendation-shows)
tell a client when earlier text was omitted. This run measures fast recall
with semantic search and recent context off. It evaluates retrieved
evidence. It cannot tell whether a generated answer would be correct.

Page rankings were identical on every pass. Both revisions found all
required pages in 414 of the 500 answerable questions. Within those 414,
complete quote coverage rose from 90.1% to 97.1%. The other 86 lacked
at least one page, which changing the passage alone cannot fix.
Both also returned a result on all 100 questions with no answer in the
notes. These false positives remain a separate issue.

## Where the original gaps went

Each category has 100 answerable questions. A recovery requires **every**
supporting quote to appear in the excerpt from its own page. All five
passes agreed on which quotes were present. Each question counts once.

| Question | Original gaps | Recovered | Still incomplete | New losses | Complete before → after |
| --- | ---: | ---: | ---: | ---: | ---: |
| Title | 10 | 8 | 2 | 0 | 90 → 98 |
| Paraphrase | 7 | 5 | 2 | 0 | 68 → 73 |
| Cross-language | 4 | 1 | 3 | 1 | 58 → 58 |
| Two pages | 13 | 10 | 3 | 1 | 76 → 85 |
| Dated choice | 7 | 7 | 0 | 0 | 81 → 88 |
| **Total** | **41** | **31** | **10** | **2** | **373 → 402** |

The [case list](cases.csv) gives the question IDs and matched quote
counts for all 41 original gaps and both new losses. Recoveries spanned
18 projects. One two-page question, `q-0090c3cee17fd2e3`, went from zero
quotes to one. It still counts as incomplete.

On 55 questions, at least one required passage started after character
400 in the source. This group contained all 41 original gaps. The other
14 lacked at least one required page. On the 45 long-note questions
with early evidence, complete quote coverage fell from 33 to 31. The 400
short-note questions held steady at 340. These groups contain different
questions, so they do not measure the effect of moving a quote in isolation.

### What still went wrong

We replayed the 12 incomplete cases with all pages present after measuring
the frozen revision. In nine of the ten remaining original gaps, the
missing quote was later in the note and the selector kept the opening.
The two losses show the opposite problem.

- On `q-3d8a0d78b65dcab9`, the second source opened with a subtitle
  reading speed limit. The project name in a later paragraph pulled the
  preview past the limit. The quote about documenting exceptions survived.
- On `q-c6424b9a5c86fd09`, the French question and the English note
  shared a place name. Its later mention displaced the opening sentence
  describing the soil where the first flowers bloomed.

## Other checks

The separate [keyword run](keywords/report.md) used up to two rare terms
from each of the same 600 questions. Second Brain found all pages for
265/500 on both revisions. The number of questions with complete quotes
rose from 241 to 258 after 19 recoveries and two losses. The paired change
was +3.4 percentage points (95% interval +1.6 to +5.4).

On the full Markdown questions, median client time was 49.8 ms before and
49.7 ms after. The 95th percentile moved from 62.3 to 63.0 ms. These
timings include local process communication and vary with system load.

On [LongMemEval-S](longmemeval/report.md) each engine searched 500
fresh indexes. Second Brain still retrieved all required sessions
for 384 of the 470 answerable histories. This workload labels sessions only,
so it cannot measure improvements to passage selection. See the
[first report](../baseline-1/README.md) for the shared sessions across
histories and other limits on interpretation.

No run reported an error. All 20,400 ranked lists matched the baseline,
and no search returned more text within the scoring budget. For Basic
Memory and QMD, every recorded search field except latency was unchanged.

## Reproduce the comparison

The baseline was recorded at [383c555](https://github.com/pcristin/second-brain-mcp/commit/383c5555ebd5e95f0392ac58c75cba7b62687922).
The [new run](https://github.com/pcristin/second-brain-mcp/commit/0df13ad6bea8a457152229348112fc8df94045ec)
used a clean checkout. The original comparison had already identified the
41 cases as a group. We developed the selector on the separate 120 questions
and synthetic examples, then froze it before the rerun. This is a regression
check on a known suite. It does not estimate the gain on new users' notes.

Both runs used the same question and judgment digests, indexed inputs, peer
libraries, settings and machine. The benchmark code hashes differ because
the [report wording changed](https://github.com/pcristin/second-brain-mcp/commit/31eb26f308386a5f0871d2a210d2d56eaf89b1fe).
The adapters, passage limits and scoring rules stayed fixed. Neither run
used model calls.

The [runbook](../../runbook.md) gives the installation and offline measurement
commands. To verify this comparison from the saved rows, run these commands
from the repository root with Python 3.12.

```sh
python3 -m unittest tests.test_retrieval_excerpts
results=benchmarks/retrieval/results
python3 -m benchmarks.retrieval.report "$results/excerpts-1/held-out" \
  --baseline "$results/baseline-1/held-out"
```

The test checks all five reports, compares the ranked IDs and
rebuilds the [case list](cases.csv) in memory. The comparison command prints
the paired differences and the question IDs that gained or lost coverage.
Use the [inspection instructions](../../runbook.md#inspect-a-markdown-miss)
to look up a synthetic example. Reserve fresh projects for an independent
evaluation of any change informed by these cases.

| Run | Measurements | Recorded inputs and results |
| --- | ---: | --- |
| [Smoke A](smoke-a/report.md) | 450 | [Manifest](smoke-a/manifest.json) · [Rows](smoke-a/rows.jsonl.gz) |
| [Smoke B](smoke-b/report.md) | 450 | [Manifest](smoke-b/manifest.json) · [Rows](smoke-b/rows.jsonl.gz) |
| [Full questions](held-out/report.md) | 9,000 | [Manifest](held-out/manifest.json) · [Rows](held-out/rows.jsonl.gz) |
| [Keywords](keywords/report.md) | 9,000 | [Manifest](keywords/manifest.json) · [Rows](keywords/rows.jsonl.gz) |
| [LongMemEval-S](longmemeval/report.md) | 1,500 | [Manifest](longmemeval/manifest.json) · [Rows](longmemeval/rows.jsonl.gz) |

The two smoke runs agreed on every observation except elapsed time.
The rows omit question text, passages and conversations.
