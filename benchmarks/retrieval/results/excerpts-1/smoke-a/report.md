# Retrieval measurements · smoke · natural

30 distinct questions, 5 measured passes per engine. Each request permits 5 ranked results and 2,000 characters.

Scores measure retrieved sources. A negative counts any returned result as a false positive. Errors stay in the denominator. An empty response during a failure is inconclusive.

| Engine | Slice | Questions | Attempts | Hit@1 | Recall@5 | All@5 | nDCG@5 | MRR@5 | Quotes@5 | p50 ms | p95 ms | Errors |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| second | Overall | 30 | 150 | 0.600 | 0.720 | 0.720 | 0.666 | 0.653 | 0.720 | 23.335 | 28.431 | 0 |
| second | exact | 5 | 25 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 22.602 | 24.668 | 0 |
| second | multi_page | 5 | 25 | 1.000 | 1.000 | 1.000 | 0.975 | 1.000 | 1.000 | 24.805 | 28.431 | 0 |
| second | multilingual | 5 | 25 | 0.400 | 0.600 | 0.600 | 0.500 | 0.467 | 0.600 | 21.531 | 24.264 | 0 |
| second | paraphrase | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 24.593 | 34.904 | 0 |
| second | superseded | 5 | 25 | 0.600 | 1.000 | 1.000 | 0.852 | 0.800 | 1.000 | 23.027 | 28.228 | 0 |
| second | unanswerable | 5 | 25 | — | — | — | — | — | — | 23.276 | 28.960 | 0 |
| basic | Overall | 30 | 150 | 0.440 | 0.480 | 0.480 | 0.465 | 0.460 | 0.480 | 6.353 | 8.098 | 0 |
| basic | exact | 5 | 25 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 6.157 | 7.191 | 0 |
| basic | multi_page | 5 | 25 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 6.922 | 7.769 | 0 |
| basic | multilingual | 5 | 25 | 0.000 | 0.200 | 0.200 | 0.126 | 0.100 | 0.200 | 7.021 | 8.805 | 0 |
| basic | paraphrase | 5 | 25 | 0.200 | 0.200 | 0.200 | 0.200 | 0.200 | 0.200 | 6.841 | 9.023 | 0 |
| basic | superseded | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 3.821 | 4.493 | 0 |
| basic | unanswerable | 5 | 25 | — | — | — | — | — | — | 5.826 | 7.938 | 0 |
| qmd | Overall | 30 | 150 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.060 | 1.408 | 0 |
| qmd | exact | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.004 | 1.510 | 0 |
| qmd | multi_page | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.150 | 1.399 | 0 |
| qmd | multilingual | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.051 | 1.531 | 0 |
| qmd | paraphrase | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.129 | 1.360 | 0 |
| qmd | superseded | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.052 | 1.275 | 0 |
| qmd | unanswerable | 5 | 25 | — | — | — | — | — | — | 0.969 | 1.278 | 0 |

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
| second | 509.558 | 531.965 | 509.604 | 36.242 | 23.335 | 28.431 | 412.493 | 49.137 | 0.516 |
| basic | 5126.111 | 8183.254 | 4361.870 | 29.129 | 6.353 | 8.098 | 267.493 | 144.602 | 4.980 |
| qmd | 184.794 | 104.366 | 144.204 | 6.171 | 1.060 | 1.408 | 25.922 | 82.227 | 0.699 |

All engines use local stdio and clean application homes. Peak memory covers the worker. Auxiliary storage excludes the Markdown input and dependencies. See the manifest for environment, versions and digests. See the JSON summary for all cutoffs and breakdowns.

## Reproduce this run

Use the revision from the manifest in the offline environment described in the runbook. Set OUTPUT to a new directory outside the checkout. For peer runs set TOOLS to the installed libraries. For LongMemEval-S set SOURCE to the pinned file.

```sh
.venv/bin/python -m benchmarks.retrieval.run --suite smoke --style natural --repeats 5 --engines second basic qmd --tools "$TOOLS" --out "$OUTPUT"
```
