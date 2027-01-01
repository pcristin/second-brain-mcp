# When a note mentions the project but lacks the answer

Fast recall withheld results for **3 of 100** unanswerable questions
on the larger comparison, up from zero. It still returned results for
97. All 500 answerable questions kept exactly the same ranked paths
and quote matches. The estimated gain in abstention was 3 percentage
points, with a paired 95% interval from 0 to 7 points. That interval
includes zero.

A note about a ferry's pet policy might explain where a dog can travel
without saying what the fare is. For a direct question about the fare,
fast lexical search now checks for a possible price on a relevant page.
If it finds no clue it can withhold the results. A keyword search for
the ferry still finds the note. See [how to recognize an abstention](../../../../docs/retrieval-metrics.md#when-fast-recall-withholds-a-match).

## Results

A false positive means that at least one source came back on an
unanswerable question. On answerable questions we checked all required
pages in the top five and all required quotes in the first 400 returned
characters per page. Both measures stayed the same in every row.

| Input | Answerable | All pages | All quotes | False positives before → after |
| --- | ---: | ---: | ---: | ---: |
| v1 smoke | 25 | 18 | 18 | 5/5 → 0/5 |
| v2 development | 100 | 83 | 83 | 20/20 → 15/20 |
| v2 full questions | 500 | 414 | 405 | 100/100 → 97/100 |
| v2 keywords | 500 | 265 | 258 | 100/100 → 100/100 |

We also checked individual sources so that a partial loss on a two-page
question could not go unnoticed. The full questions kept 514 of 600
required pages and 505 of 600 quotes. Keywords kept 339 pages and 331
quotes. Development kept 103 of 120 pages and quotes. Smoke kept 23 of
30. No question lost a previously retrieved page or supporting quote.

The three full questions that stopped returning results were
`q-bccfc35c9eb9035c`, `q-d0dfe4b528ea37fc` and `q-fecb659c8f02b975`.
The [development check](../../runbook.md#check-retrieval-before-a-release)
now protects the five new development abstentions individually.
The inputs, page and quote exceptions, and reading budget are unchanged.

| Input | Median ms before → after | p95 ms before → after |
| --- | ---: | ---: |
| v1 smoke | 23.0 → 22.1 | 27.8 → 30.1 |
| v2 development | 48.0 → 46.2 | 61.5 → 54.4 |
| v2 full questions | 49.2 → 48.8 | 61.1 → 59.5 |
| v2 keywords | 36.1 → 35.8 | 45.4 → 44.7 |

All five passes agreed on paths and quote positions within each build.
The v2 comparison paired 6,600 attempts, including 3,000 keyword
searches. The separate smoke comparison paired 150. We saw no errors
or inconclusive attempts. Timings describe these runs on one machine.

## What the check misses

A date can belong to a nearby event. In one development question, a
drawing shows a pear tree in a particular year. That date cannot tell
us when the tree was planted. The search still returned the page.
A possible value is a reason to read a source, never proof of an answer.
The check can also miss a paraphrase and withhold a useful source.
It covers a limited set of direct English questions. These results say
little about other languages, other vaults or semantic search.

The [first revision](https://github.com/pcristin/second-brain-mcp/commit/cbf260c160bc151bb967e3697663597d2a569198)
withheld four development results and two full results. We [revised
the handling of counts, dates, payments and product models](https://github.com/pcristin/second-brain-mcp/commit/797b029fcfe6780b43216d9e8e19c94071c9565b)
using development questions and invented examples. That raised the
counts to five and three. Review then found that an unrelated number
could stand in for a phone number and that another restaurant's lunch
price could look relevant. The [next revision](https://github.com/pcristin/second-brain-mcp/commit/3616670aa4919571a4dac942524ca4f63634346f)
tightened those rules but let a revision link stand in for an answer.
The final check can use an earlier title to recognize a renamed project.
It still requires a clue on a selected page. The same five development
questions and three full questions gained an abstention after each fix.

Each revision was fixed before its comparison. This is a known synthetic
regression set. The smoke and development gains overstate what we saw
on the larger set.

## Reproduce the comparison

Follow the [runbook](../../runbook.md) in clean checkouts of
[v0.9.0](https://github.com/pcristin/second-brain-mcp/commit/79aeac340b760164a0c6f624dad992579351eef9)
and the [reviewed search](https://github.com/pcristin/second-brain-mcp/commit/6e1c5dc4e354734bef8bd767c1b737d68d32a4ed).
Use the same machine and locked dependencies. Run offline from each
checkout, with output outside the repository. Second Brain uses fast
mode without recent pages, semantic search or model calls.

```sh
out=$(mktemp -d)
printf 'Output directory %s\n' "$out"
.venv/bin/python -m benchmarks.retrieval.run --suite smoke --engines second --repeats 5 --out "$out/smoke"
.venv/bin/python -m benchmarks.retrieval.run --suite development --engines second --repeats 5 --out "$out/dev"
.venv/bin/python -m benchmarks.retrieval.run --suite held-out --engines second --repeats 5 --out "$out/full"
.venv/bin/python -m benchmarks.retrieval.run --suite held-out --engines second --repeats 5 --style keywords --out "$out/keywords"
```

Set `before` and `after` to the two output directories.

```sh
for suite in smoke dev full keywords
do
  .venv/bin/python -m benchmarks.retrieval.report "$before/$suite" --verify
  .venv/bin/python -m benchmarks.retrieval.report "$after/$suite" --verify
  .venv/bin/python -m benchmarks.retrieval.report "$after/$suite" --baseline "$before/$suite"
done
```

For the interval, take one paired outcome per project on the 100 full
unanswerable questions, sorted by question ID. Score a new abstention
as +1, a lost abstention as −1 and no change as 0. With Python's
`random.Random(2837).choices`, sample 100 outcomes with replacement
2,000 times. Take the 2.5th and 97.5th percentiles of the sample means
using the [benchmark percentile function](../../metrics.py). Each project
contributes one negative. Repeated timings add no independent questions.
