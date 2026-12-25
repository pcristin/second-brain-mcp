# Choosing a retrieval benchmark

A user asks a question and an agent gets five ranked sources. Does the
agent have every source it needs, and did it receive the supporting words
within its reading budget? The two outcomes can differ. Keep this task
separate from grading an answer produced by a language model.

## What shaped this design

| Precedent | Decision for this project |
| --- | --- |
| [Basic Memory](https://github.com/basicmachines-co/basic-memory/blob/main/benchmarks/README.md#longmemeval-s) offers a 25-question development slice and a full 500-history run. It checks ingestion, isolates histories and grades answers separately. | Keep development runs cheap. Verify each index and give every history its own home. Score source retrieval without a model judge. |
| [QMD's example](https://github.com/tobi/qmd/blob/v2.9.0/src/bench/fixtures/example.json) has ten queries across six files. Its [benchmark command](https://github.com/tobi/qmd/tree/v2.9.0#benchmarking) separates four search modes. [The lexical parser](https://github.com/tobi/qmd/blob/v2.9.0/src/store.ts#L5260-L5261) joins positive terms with AND. | Keep a small installation check. Name the actual mode and input style. Give every engine the same full question and report the shared keyword diagnostic separately. |
| [LongMemEval](https://arxiv.org/abs/2410.10813) evaluates 500 questions covering facts, reasoning across sessions, time, changes and abstention. Its [session labels](https://github.com/xiaowu0162/LongMemEval/blob/main/README.md?plain=1#L88) support direct retrieval evaluation. | Keep dates, competing revisions, two-source questions and unknowns in our workload. Add a pinned external check against all 500 histories. |
| [LoCoMo](https://github.com/snap-research/locomo) groups many questions into ten conversations. [BEIR](https://arxiv.org/abs/2104.08663) evaluates across heterogeneous retrieval datasets with lexical baselines. | Count independent topics as well as questions. Show per-workload, category and domain results. Keep a simple lexical reference available. |
| An [independent LoCoMo audit](https://github.com/dial481/locomo-audit) reports 99 errors affecting answers and 57 affecting citations alone among 1,540 questions. | Check the source passages as well as the answers. A correct answer with a wrong citation can give a good retriever a failing score. |
| [Sakai on topic set size](https://link.springer.com/article/10.1007/s10791-015-9273-z) relates evaluation precision to the topic count and the variance of the actual measure. | Show paired uncertainty and sample sizes. Repeated timings cannot increase the number of independent questions. |

## Two workloads and a quick check

| Workload | Indexed input | Use |
| --- | --- | --- |
| v1 smoke | 100 short notes, optionally 1,000 including patterned distractors | Exercise installation, path mapping, controls and deterministic scoring with 30 development questions. Keep the original 30 held-out questions for reproducibility. |
| v2 Markdown | 1,000 separately authored synthetic notes, one shared wiki | Tune on 120 questions from 20 projects. Measure on 600 questions from 100 other projects. |
| LongMemEval-S | 500 isolated histories of dated chat sessions rendered as Markdown | Check transfer to an independently created public dataset with different terminology, document length and evidence counts. |

### How many questions are enough?

A single miss moved a v1 category by 20 percentage points. In v2 each
category has 100 held-out questions, one per project, so the same change
moves it by one point. For scale, a binary rate near 50% with 100
independent observations has a rough 95% margin of 9.8 points
(`1.96 × sqrt(0.25 / 100)`). This is a planning calculation. The actual
uncertainty depends on the paired results. The five answerable questions
per project share notes and wording. Treating those 500 cases, or five
timings of each one, as independent projects understates uncertainty.

For a future version, use the observed variation between projects to plan
how much data to add. For example, average the paired differences in
all-source success within each project. With standard deviation `s`
across those project averages, a rough target for a 95% interval of
half-width `h` is `ceil((1.96 × s / h)²)` independent projects of the
same size. This approximation assumes similar variation in a new sample.
Fix the size in advance. Adding questions until a comparison looks
favorable would make its interval hard to interpret.

Within each of ten domains, two projects are for development and ten
are for evaluation. One project supplies a title lookup, a paraphrase,
a cross-language lookup, a two-page request, a dated choice between
revisions and a plausible request for an absent fact. Each domain adds
four competing notes. The held-out split has 500 answerable questions
and 100 negatives. Fifty dated questions seek an earlier rule and fifty
seek a later one. The four non-English languages each have 25 held-out
questions about English notes. Report the smaller slices descriptively.

The scenarios are AI-authored fiction with a separate review of the
judgments. They share a designed structure, named projects
and balanced categories. Real personal notes may be longer, less explicit,
uneven in topic frequency or missing relevant sources. These public inputs
can be read by anyone. A procedural holdout protects against tuning on
a particular run but cannot ensure secrecy or rule out training exposure.

### How much does a project name tell us?

Every question names its project, as do all eight core pages in their
titles or bodies. Each extra note names one project. Counting matches
after case folding and splitting on punctuation and whitespace, 64 of the
100 held-out projects have eight matching pages and 36 have nine.

Suppose a method identifies the project perfectly, then chooses five
distinct matching pages uniformly at random. Among `n` matches, it
covers a single required source with probability `5/n` and both required
sources with probability `(5/n) × (4/(n−1))`. Averaging over held-out
projects gives **60%** for one source and **32.86%** for two. The four
single-source questions and one two-source question per project give
**54.57%** overall on answerable questions. These are calculated reference
values. No search engine was run to obtain them. Name matching can account
for substantial source coverage even with random ordering within each
project. This calculation says little about finding passages or handling
questions that omit the name.

### When the page is longer than the excerpt

In the first draft every note fit in 400 characters. Even a retriever
that always returned the beginning of a page could pass the passage
check. Before any v2 search, we used seed 2837 and the design labels to
select four development and twenty held-out projects for longer notes.
All eight core pages in each selected project grew, including both dated
alternatives and the distractor. Exact lengths still vary. Eleven held-out
projects and one development project in this group have a ninth matching
page that stayed short. Length can therefore rule out that distractor.

Within each domain we shuffled eligible pairs of held-out projects
with different languages and opposite date periods. We took the first
combination across all ten domains with five questions per language.
For development we drew a balanced set across four domains, one
project per language and two per period.

Each project has six supporting passages for five answerable questions.
In each split we shuffled the selected projects into pairs and randomly
chose three passage positions for the first project in a pair to place
late. Its partner used the other three. On every project, three passages
end within the first 400 Unicode characters and three start beyond them.
Each question type contributes equally many early and late *passages*
across the group. For the question-level breakdown, a two-page request
goes in the late group if either passage is late.

The held-out set therefore has 100 answerable questions on long pages
and 400 on short pages. On long pages, 60 of the 120 required passages
start after character 400. This affects 55 questions. The remaining 45
have all their evidence near the start. Interpret these slices as
diagnostics. The short and long groups use different projects. Within
the same 20 long projects, the early and late groups use different
questions and supporting passages. Neither comparison isolates the
effect of length or position. The position label describes the original
Markdown. The excerpt score checks only the text actually returned to
the client.

## Freeze the experiment before running the holdout

1. Record code and dependency versions, fixture and index digests, modes,
   seeds, resource budgets, host information and exact commands. Develop
   only on v1 smoke or v2 development queries. Resolve ambiguous labels
   before collecting results. A label change requires a new fixture version.
2. Give every engine the same UTF-8 bytes and paths. Expose only one
   current query at a time. Never send category, gold ID, evidence, expected
   answer or previous results to the engine. Check complete index coverage,
   a known positive and an absent token in disposable runs.
3. For the primary run, pass the full question unchanged. For a separate
   keyword diagnostic, select up to two distinct query tokens with the
   lowest positive document frequencies in the input. Use no relevance
   labels or engine feedback. Keep those results separate from the primary
   table. A multi-page question can lose essential words during shortening.
4. Allow five native ranks and 400 Unicode characters of returned text per
   rank. Keep duplicate positions. Count each relevant path once. Do not
   reopen a page to fill a missing passage. Keep timeouts, invalid responses
   and errors visible. A failed request cannot earn a clean abstention.
5. Report **all required sources at five** as the primary outcome on
   answerable questions. Also report Hit, distinct Recall, MRR and binary
   nDCG at 1, 3 and 5. With multiple sources, only the first occurrence
   of each relevant document earns discounted gain. Use the ideal order
   of the available required documents at that cutoff. Track exact
   supporting quotes separately when available. On negatives, report
   returns, clean empty responses and inconclusive results separately.
6. Compare engines on the same questions. For uncertainty, resample whole
   projects or question families with replacement, preserving pairings and
   repetitions. Use 2,000 draws with seed 2837 and report the 2.5th and
   97.5th percentiles of the paired differences. State the number of groups.
   Very small slices and saturated scores can give misleadingly tight
   intervals. Reserve interpretation for the predeclared primary measure.
7. For shared Markdown, separate startup, index build, first request after a
   process restart, five warmed passes and edit visibility. Rotate the engine
   order and shuffle queries with a fixed seed. Report client wall-clock
   p50 and p95, auxiliary disk usage and peak worker memory. Keep machine,
   transport and model conditions comparable. A first request on a new
   history belongs in a separate timing table.

## External memory check

Use the [cleaned LongMemEval-S release](https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/tree/98d7416c24c778c2fee6e6f3006e7a073259d48f).
Fetch the public input separately into a new temporary directory. The
converter works offline and never downloads data during tests.

```sh
work=$(mktemp -d)
curl --fail --location --output "$work/longmemeval_s_cleaned.json" \
  https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/98d7416c24c778c2fee6e6f3006e7a073259d48f/longmemeval_s_cleaned.json
python3 scripts/longmemeval_corpus.py "$work/longmemeval_s_cleaned.json"
```

The [converter](../../scripts/longmemeval_corpus.py) checks SHA-256
`d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442`
before yielding a history. Its audit prints only counts and digests.
The pinned file produces 23,867 session pages across 500 separate wiki
roots. Every session keeps its timestamp, speaker roles and message text.
Normalize CRLF to LF in the five affected sessions so text and byte
readers see the same data. The SHA-256 of the ordered history IDs,
relative paths and file hashes is
`0b7fa2f6131142aaab07dc5337ff7e65d702b0e8fe011e9b6d93077bc06a83b0`.
Only position and date contribute to a session filename. Original IDs,
gold answers and `has_answer` flags stay outside the index.

The following rules follow from inspecting the pinned source.

- Preserve the 13 repeated filler IDs as separate dated occurrences.
  Every required session resolves unambiguously. Fail on missing or
  ambiguous positive IDs.
- Use `answer_session_ids` for the 470 answerable questions. In 32 of
  those histories, turn flags omit at least one labeled session. There
  is no claim about the exact passages returned on this track.
- The 30 `_abs` questions ask for an absent fact even though the file
  includes related session IDs. Score them as negative controls. Their
  paired variants share a family when resampling. There are 471 distinct
  family identifiers overall.
- Three questions require six sessions. Keep them in the denominator
  and flag the top-five ceiling. At most 467 of 470 answerable questions
  can achieve full coverage at five.

Use the 470 answerable question families for the primary paired analysis.
Removing only the rendered heading and following blank line from each of
890 supporting sessions leaves 859 distinct UTF-8 bodies, including speaker
roles. Each of 31 bodies occurs twice, linking 18 pairs of answerable
questions. As a secondary sensitivity check, join questions that share an
identical supporting body and repeat the paired resampling with the
resulting 452 groups. Recurring distractors or common phrasing can still
correlate results across groups.

This adaptation evaluates session retrieval on a fixed Markdown rendering.
Follow the authors' [flat retrieval input](https://github.com/xiaowu0162/LongMemEval/blob/main/src/retrieval/run_retrieval.py#L254-L275).
Send the original question alone to search and preserve the required
question date separately for a reader. Adding a timestamp to the text
would introduce literal search terms, including extra required terms in
QMD. The paper evaluates [time-aware query expansion](https://arxiv.org/html/2410.10813v1#S5.SS4)
as a separate intervention.

Relative expressions such as “last month” can be ambiguous without
the question date. Keep all 500 histories, show the 127 answerable
temporal-reasoning cases separately and also check results on the other
343 positives. Those labels describe question types and do not identify
every relative expression. These scores measure retrieval from the given
words. They cannot establish whether an engine resolves dates correctly.
Official answer-accuracy scores include a reader and grading process and
cannot be compared directly. Never combine these outcomes with the single
shared-wiki results. Keep the source file, rendered conversations, raw
queries and snippets out of public artifacts.
