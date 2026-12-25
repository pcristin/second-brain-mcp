# Retrieval measurements · smoke · natural

30 distinct questions, 5 measured passes per engine. Each request permits 5 ranked results and 2,000 characters.

Scores measure retrieved sources. A negative counts any returned result as a false positive. Errors stay in the denominator. An empty response during a failure is inconclusive.

| Engine | Slice | Questions | Attempts | Hit@1 | Recall@5 | All@5 | nDCG@5 | MRR@5 | Quotes@5 | p50 ms | p95 ms | Errors |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| second | Overall | 30 | 150 | 0.600 | 0.720 | 0.720 | 0.666 | 0.653 | 0.720 | 23.634 | 31.015 | 0 |
| second | exact | 5 | 25 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 22.483 | 25.846 | 0 |
| second | multi_page | 5 | 25 | 1.000 | 1.000 | 1.000 | 0.975 | 1.000 | 1.000 | 24.410 | 29.023 | 0 |
| second | multilingual | 5 | 25 | 0.400 | 0.600 | 0.600 | 0.500 | 0.467 | 0.600 | 22.421 | 28.643 | 0 |
| second | paraphrase | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 24.317 | 35.892 | 0 |
| second | superseded | 5 | 25 | 0.600 | 1.000 | 1.000 | 0.852 | 0.800 | 1.000 | 24.682 | 31.483 | 0 |
| second | unanswerable | 5 | 25 | — | — | — | — | — | — | 24.347 | 31.391 | 0 |
| basic | Overall | 30 | 150 | 0.440 | 0.480 | 0.480 | 0.465 | 0.460 | 0.480 | 6.229 | 8.581 | 0 |
| basic | exact | 5 | 25 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 6.229 | 7.058 | 0 |
| basic | multi_page | 5 | 25 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 6.706 | 8.193 | 0 |
| basic | multilingual | 5 | 25 | 0.000 | 0.200 | 0.200 | 0.126 | 0.100 | 0.200 | 6.642 | 8.777 | 0 |
| basic | paraphrase | 5 | 25 | 0.200 | 0.200 | 0.200 | 0.200 | 0.200 | 0.200 | 6.460 | 8.670 | 0 |
| basic | superseded | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 4.025 | 5.109 | 0 |
| basic | unanswerable | 5 | 25 | — | — | — | — | — | — | 5.965 | 9.519 | 0 |
| qmd | Overall | 30 | 150 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.119 | 1.693 | 0 |
| qmd | exact | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.076 | 1.539 | 0 |
| qmd | multi_page | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.254 | 1.774 | 0 |
| qmd | multilingual | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.145 | 1.662 | 0 |
| qmd | paraphrase | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.254 | 1.710 | 0 |
| qmd | superseded | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.083 | 1.529 | 0 |
| qmd | unanswerable | 5 | 25 | — | — | — | — | — | — | 1.008 | 1.534 | 0 |

Latency includes attempted calls and timeouts. Skipped requests stay in the quality counts.

Ranking scores use 25 answerable questions. 0 require more than five sources. All@5 requires all relevant documents. Quotes@5 requires the annotated text from every relevant document in the returned passages. A dash marks an unavailable measure.

## Negative controls

| Engine | Questions | Requests | False positives | Empty | Inconclusive |
|---|---:|---:|---:|---:|---:|
| second | 5 | 25 | 25 | 0 | 0 |
| basic | 5 | 25 | 20 | 5 | 0 |
| qmd | 5 | 25 | 0 | 25 | 0 |

Counts include all measured passes. No generated answers were graded.

## Paired differences in All@5

95% percentile intervals resample whole topics or question families 2,000 times with seed 2837. Repeated measurements of a question travel together. These intervals describe variation across this workload. They omit annotation and model uncertainty.

- second minus basic 0.240, interval [0.200, 0.320], 5 groups
- second minus qmd 0.720, interval [0.640, 0.800], 5 groups
- basic minus qmd 0.480, interval [0.400, 0.560], 5 groups

## Costs

Warm queries follow a process restart, one timed cold probe and a negative control. The OS page cache stays warm. The edit probe includes an explicit rescan.

| Engine | Start ms | Index ms | Restart ms | Cold probe ms | p50 ms | p95 ms | Edit ms | Peak MiB | Auxiliary MiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| second | 566.124 | 498.481 | 528.579 | 38.707 | 23.634 | 31.015 | 394.492 | 49.051 | 0.516 |
| basic | 4906.134 | 8807.438 | 4150.087 | 26.865 | 6.229 | 8.581 | 254.752 | 144.297 | 4.980 |
| qmd | 139.331 | 101.444 | 143.594 | 5.832 | 1.119 | 1.693 | 33.178 | 81.324 | 0.699 |

All engines use local stdio and clean application homes. Peak memory covers the worker. Auxiliary storage excludes the Markdown input and dependencies. See the manifest for environment, versions and digests. See the JSON summary for all cutoffs and breakdowns.

## Reproduce this run

Use the revision from the manifest in the offline environment described in the runbook. Set OUTPUT to a new directory outside the checkout. For peer runs set TOOLS to the installed libraries. For LongMemEval-S set SOURCE to the pinned file.

```sh
.venv/bin/python -m benchmarks.retrieval.run --suite smoke --style natural --repeats 5 --engines second basic qmd --tools "$TOOLS" --out "$OUTPUT"
```
