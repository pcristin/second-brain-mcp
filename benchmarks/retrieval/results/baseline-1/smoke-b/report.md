# Retrieval measurements · smoke · natural

30 distinct questions, 5 measured passes per engine. Each request permits 5 ranked results and 2,000 characters.

Scores measure retrieved sources. A negative counts any returned result as a false positive. Errors stay in the denominator. An empty response during a failure is inconclusive.

| Engine | Slice | Questions | Attempts | Hit@1 | Recall@5 | All@5 | nDCG@5 | MRR@5 | Quotes@5 | p50 ms | p95 ms | Errors |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| second | Overall | 30 | 150 | 0.600 | 0.720 | 0.720 | 0.666 | 0.653 | 0.720 | 25.004 | 31.085 | 0 |
| second | exact | 5 | 25 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 24.207 | 30.184 | 0 |
| second | multi_page | 5 | 25 | 1.000 | 1.000 | 1.000 | 0.975 | 1.000 | 1.000 | 26.482 | 32.159 | 0 |
| second | multilingual | 5 | 25 | 0.400 | 0.600 | 0.600 | 0.500 | 0.467 | 0.600 | 23.889 | 25.849 | 0 |
| second | paraphrase | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 26.030 | 30.526 | 0 |
| second | superseded | 5 | 25 | 0.600 | 1.000 | 1.000 | 0.852 | 0.800 | 1.000 | 25.248 | 28.750 | 0 |
| second | unanswerable | 5 | 25 | — | — | — | — | — | — | 24.390 | 31.085 | 0 |
| basic | Overall | 30 | 150 | 0.440 | 0.480 | 0.480 | 0.465 | 0.460 | 0.480 | 6.779 | 8.636 | 0 |
| basic | exact | 5 | 25 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 6.675 | 8.245 | 0 |
| basic | multi_page | 5 | 25 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 7.377 | 8.719 | 0 |
| basic | multilingual | 5 | 25 | 0.000 | 0.200 | 0.200 | 0.126 | 0.100 | 0.200 | 7.221 | 8.327 | 0 |
| basic | paraphrase | 5 | 25 | 0.200 | 0.200 | 0.200 | 0.200 | 0.200 | 0.200 | 7.259 | 9.177 | 0 |
| basic | superseded | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 4.485 | 5.557 | 0 |
| basic | unanswerable | 5 | 25 | — | — | — | — | — | — | 6.354 | 7.775 | 0 |
| qmd | Overall | 30 | 150 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.227 | 1.647 | 0 |
| qmd | exact | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.157 | 1.460 | 0 |
| qmd | multi_page | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.384 | 1.702 | 0 |
| qmd | multilingual | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.194 | 1.802 | 0 |
| qmd | paraphrase | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.310 | 1.665 | 0 |
| qmd | superseded | 5 | 25 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.149 | 1.569 | 0 |
| qmd | unanswerable | 5 | 25 | — | — | — | — | — | — | 1.144 | 1.411 | 0 |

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
| second | 561.983 | 540.625 | 538.198 | 37.675 | 25.004 | 31.085 | 392.011 | 49.055 | 0.516 |
| basic | 5496.078 | 9418.728 | 4691.984 | 30.802 | 6.779 | 8.636 | 287.189 | 144.516 | 4.980 |
| qmd | 153.074 | 116.342 | 134.883 | 6.133 | 1.227 | 1.647 | 27.633 | 81.066 | 0.699 |

All engines use local stdio and clean application homes. Peak memory covers the worker. Auxiliary storage excludes the Markdown input and dependencies. See the manifest for environment, versions and digests. See the JSON summary for all cutoffs and breakdowns.

## Reproduce this run

Use the revision from the manifest in the offline environment described in the runbook. Set OUTPUT to a new directory outside the checkout. For peer runs set TOOLS to the installed libraries. For LongMemEval-S set SOURCE to the pinned file.

```sh
.venv/bin/python -m benchmarks.retrieval.run --suite smoke --style natural --repeats 5 --engines second basic qmd --tools "$TOOLS" --out "$OUTPUT"
```
