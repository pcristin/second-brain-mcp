# Choosing a quote when a project name repeats

The selector returned every required quote on **405 of 500** answerable
questions, up from 402. Three questions gained complete coverage. None
lost it. We also checked each page separately, including questions
missing another source. The number of required quotes shown rose from
502 to 505 out of 600, with no individual losses.

The change was +0.6 percentage points, with a paired 95% interval from
0.0 to +1.4 points. That interval includes zero. We can measure the
difference on this known synthetic set. Its size on other notes is unknown.

Both revisions found all required pages on 414 questions. Of those, nine
still lacked a complete set of quotes. Another 86 lacked a required page.
Changing the excerpt cannot recover those pages.

## Results

| Questions | Answerable | All pages in top five | All quotes before → after | Gained | Lost | False positives |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Development | 100 | 83 | 83 → 83 | 0 | 0 | 20/20 |
| Full questions | 500 | 414 | 402 → 405 | 3 | 0 | 100/100 |
| Keywords | 500 | 265 | 258 → 258 | 0 | 0 | 100/100 |

All 6,600 ranked lists matched between revisions. Each question counts
once per comparison. All five passes agreed on source and quote outcomes.
No search reported an error. Both revisions returned results for every
unanswerable question. These count as false positives.

| Category | Answerable | Pages | Quotes before | Quotes after |
| --- | ---: | ---: | ---: | ---: |
| Title | 100 | 100 | 98 | 99 |
| Two pages | 100 | 89 | 85 | 87 |
| Cross-language | 100 | 62 | 58 | 58 |
| Paraphrase | 100 | 75 | 73 | 73 |
| Dated choice | 100 | 88 | 88 | 88 |

## Which passages moved

We replayed the three gains and checked the rank and `snippet_start` on
the affected page. Each offset counts Unicode characters from the start
of the retrieved text. Zero means the reader saw the opening.

| Question | Rank | Offset before | Offset after | All quotes |
| --- | ---: | ---: | ---: | --- |
| `q-0090c3cee17fd2e3` | 2 | 0 | 372 | Gained |
| `q-4855344c5ce5c239` | 1 | 0 | 329 | Gained |
| `q-6a7f2957fd2d5d82` | 3 | 0 | 421 | Gained |

The [first candidate](https://github.com/pcristin/second-brain-mcp/commit/69287acfb4a1a001efad4da473d23c4f443300ce)
recovered four questions and lost two. Review found that a trailing
“s” alone could connect unrelated words. After restricting that rule,
a development case showed that a lone word from a heading could
displace a literal clue. We limited that use to breaking ties. The
revised selector recovered three of the initial four gains and kept
both previously lost passages.

## Reproduce the comparison

Use the [retrieval runbook](../../runbook.md) with two clean checkouts,
one at [the baseline](https://github.com/pcristin/second-brain-mcp/commit/4e463e161210a32e6014602663420cee924f9c80)
and one at [the revised selector](https://github.com/pcristin/second-brain-mcp/commit/51e4cd8afc2e4d8adfec4661512fbc6a86c949e2).
Run the following from each checkout on the same machine with the
locked dependencies, offline. Keep each output directory outside both
checkouts.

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

Second Brain ran in fast mode without recent notes, semantic search or
model calls. The questions, 1,000 notes, scoring code and 400-character
budget per rank matched. Every required page had to supply its own exact
quote within that budget. We computed the interval with 2,000 paired
resamples of 100 projects. Development used separate questions and
invented examples. The [previous comparison](../excerpts-1/README.md)
and the first candidate had already exposed cases on this suite. We
froze each revision before its run. Treat this as a regression check.
