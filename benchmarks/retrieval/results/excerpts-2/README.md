# Choosing a quote when a project name repeats

The new selector returned every required quote on **404/500** answerable questions, up from 402/500. Four questions gained complete coverage and two lost it. The change was 0.4 percentage points, with a paired 95% interval of -0.4 to +1.2 points. This interval includes zero. We can measure the improvement on these synthetic notes. Its size on other notes is unknown.

The two revisions found all required pages on 414 questions. Of those, 10 still lacked a complete set of quotes. Another 86 lacked a required page. Changing the excerpt cannot recover those pages.

## Results

| Questions | Answerable | All pages in top five | All quotes before → after | Gained | Lost | False positives |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Development | 100 | 83 | 83 → 83 | 0 | 0 | 20/20 |
| Full questions | 500 | 414 | 402 → 404 | 4 | 2 | 100/100 |
| Keywords | 500 | 265 | 258 → 258 | 0 | 0 | 100/100 |

All 6,600 ranked lists matched between revisions. Only the displayed passage can change here. Each question counts once. All five passes agreed on the source and quote outcomes and reported no errors. False positives count questions with no answer in the notes that still returned a result. Both revisions returned results on all of them.

| Category | Answerable | Pages | Quotes before | Quotes after |
| --- | ---: | ---: | ---: | ---: |
| Title | 100 | 100 | 98 | 99 |
| Two pages | 100 | 89 | 85 | 87 |
| Cross-language | 100 | 62 | 58 | 58 |
| Paraphrase | 100 | 75 | 73 | 72 |
| Dated choice | 100 | 88 | 88 | 88 |

## Which passages moved

In a separate replay of the six changed questions, we checked the rank and `snippet_start` on the affected page. Each offset counts Unicode characters from the beginning of the retrieved text. Zero means the reader saw the opening.

| Question | Rank | Offset before | Offset after | All quotes |
| --- | ---: | ---: | ---: | --- |
| `q-0090c3cee17fd2e3` | 2 | 0 | 372 | Gained |
| `q-28d10a04715ea757` | 2 | 0 | 380 | Gained |
| `q-4855344c5ce5c239` | 1 | 0 | 329 | Gained |
| `q-6a7f2957fd2d5d82` | 3 | 0 | 421 | Gained |
| `q-35c8a7ba6607b027` | 3 | 373 | 0 | Lost |
| `q-e75b9ed8a027250d` | 1 | 366 | 0 | Lost |

- On `q-35c8a7ba6607b027`, an earlier passage about flowers matched a word form. The camera instruction fell outside the excerpt.
- On `q-e75b9ed8a027250d`, a heading word pointed to an earlier paragraph and the explanation of the echo fell outside the excerpt.

Using only the two rarest available words from each question produced no gains or losses. Both revisions returned all quotes on 258/500 questions.

## Reproduce the comparison

Use the [retrieval runbook](../../runbook.md) and two clean checkouts, one at [the baseline](https://github.com/pcristin/second-brain-mcp/commit/4e463e161210a32e6014602663420cee924f9c80) and one at [the frozen selector](https://github.com/pcristin/second-brain-mcp/commit/69287acfb4a1a001efad4da473d23c4f443300ce). Run the following from each checkout, creating a fresh directory outside both trees for each run. Use the same machine and locked dependencies in an offline environment.

```sh
out=$(mktemp -d)
printf 'Output directory %s\n' "$out"
.venv/bin/python -m benchmarks.retrieval.run --suite development --engines second --repeats 5 --out "$out/dev"
.venv/bin/python -m benchmarks.retrieval.run --suite held-out --engines second --repeats 5 --out "$out/full"
.venv/bin/python -m benchmarks.retrieval.run --suite held-out --engines second --repeats 5 --style keywords --out "$out/keywords"
```

Set `before` and `after` to the two output directories. Verify both reports and compare the paired results.

```sh
for suite in dev full keywords
do
  .venv/bin/python -m benchmarks.retrieval.report "$before/$suite" --verify
  .venv/bin/python -m benchmarks.retrieval.report "$after/$suite" --verify
  .venv/bin/python -m benchmarks.retrieval.report "$after/$suite" --baseline "$before/$suite"
done
```

Second Brain ran in fast mode without recent notes, semantic search or model calls. The questions, 1,000 notes, scoring code and 400-character budget per rank matched. Every required page had to supply its own exact quote within that budget. Intervals use 2,000 paired resamples of 100 projects. The [previous comparison](../excerpts-1/README.md) already described failure patterns in this set. Development used separate questions and invented examples. We froze the selector before scoring the 600 evaluation questions and inspected changed excerpts afterward. This is a regression check on a known suite.
