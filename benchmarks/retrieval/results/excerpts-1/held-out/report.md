# Retrieval measurements · held-out · natural

600 distinct questions, 5 measured passes per engine. Each request permits 5 ranked results and 2,000 characters.

Scores measure retrieved sources. A negative counts any returned result as a false positive. Errors stay in the denominator. An empty response during a failure is inconclusive.

| Engine | Slice | Questions | Attempts | Hit@1 | Recall@5 | All@5 | nDCG@5 | MRR@5 | Quotes@5 | p50 ms | p95 ms | Errors |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| second | Overall | 600 | 3000 | 0.616 | 0.839 | 0.828 | 0.729 | 0.703 | 0.804 | 49.704 | 62.965 | 0 |
| second | exact | 100 | 500 | 0.990 | 1.000 | 1.000 | 0.996 | 0.995 | 0.980 | 49.926 | 62.984 | 0 |
| second | multi_page | 100 | 500 | 0.940 | 0.945 | 0.890 | 0.924 | 0.970 | 0.850 | 51.340 | 64.955 | 0 |
| second | multilingual | 100 | 500 | 0.210 | 0.620 | 0.620 | 0.404 | 0.334 | 0.580 | 46.930 | 59.084 | 0 |
| second | paraphrase | 100 | 500 | 0.530 | 0.750 | 0.750 | 0.644 | 0.609 | 0.730 | 50.524 | 62.288 | 0 |
| second | superseded | 100 | 500 | 0.410 | 0.880 | 0.880 | 0.676 | 0.607 | 0.880 | 49.473 | 61.950 | 0 |
| second | unanswerable | 100 | 500 | — | — | — | — | — | — | 49.329 | 62.791 | 0 |
| second | long pages | 120 | 600 | 0.570 | 0.750 | 0.740 | 0.667 | 0.646 | 0.620 | 51.588 | 65.151 | 0 |
| second | short pages | 480 | 2400 | 0.627 | 0.861 | 0.850 | 0.744 | 0.717 | 0.850 | 49.278 | 62.145 | 0 |
| second | early evidence | 45 | 225 | 0.600 | 0.733 | 0.733 | 0.666 | 0.643 | 0.689 | 51.840 | 65.645 | 0 |
| second | late evidence | 55 | 275 | 0.545 | 0.764 | 0.745 | 0.668 | 0.648 | 0.564 | 51.320 | 64.093 | 0 |
| basic | Overall | 600 | 3000 | 0.540 | 0.685 | 0.682 | 0.612 | 0.592 | 0.616 | 8.348 | 12.869 | 0 |
| basic | exact | 100 | 500 | 0.990 | 1.000 | 1.000 | 0.995 | 0.993 | 0.900 | 9.011 | 12.029 | 0 |
| basic | multi_page | 100 | 500 | 0.960 | 0.985 | 0.970 | 0.968 | 0.980 | 0.840 | 10.084 | 13.606 | 0 |
| basic | multilingual | 100 | 500 | 0.170 | 0.660 | 0.660 | 0.402 | 0.318 | 0.630 | 8.465 | 15.190 | 0 |
| basic | paraphrase | 100 | 500 | 0.580 | 0.780 | 0.780 | 0.696 | 0.667 | 0.710 | 8.488 | 11.353 | 0 |
| basic | superseded | 100 | 500 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 4.387 | 5.602 | 0 |
| basic | unanswerable | 100 | 500 | — | — | — | — | — | — | 8.138 | 11.575 | 0 |
| basic | long pages | 120 | 600 | 0.470 | 0.620 | 0.610 | 0.547 | 0.531 | 0.280 | 8.238 | 12.512 | 0 |
| basic | short pages | 480 | 2400 | 0.557 | 0.701 | 0.700 | 0.628 | 0.607 | 0.700 | 8.390 | 12.925 | 0 |
| basic | early evidence | 45 | 225 | 0.467 | 0.622 | 0.622 | 0.544 | 0.521 | 0.622 | 7.959 | 13.188 | 0 |
| basic | late evidence | 55 | 275 | 0.473 | 0.618 | 0.600 | 0.550 | 0.539 | 0.000 | 8.367 | 12.301 | 0 |
| qmd | Overall | 600 | 3000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.902 | 3.101 | 0 |
| qmd | exact | 100 | 500 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 2.165 | 3.219 | 0 |
| qmd | multi_page | 100 | 500 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 2.470 | 3.615 | 0 |
| qmd | multilingual | 100 | 500 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.216 | 2.205 | 0 |
| qmd | paraphrase | 100 | 500 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.867 | 2.735 | 0 |
| qmd | superseded | 100 | 500 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.878 | 2.972 | 0 |
| qmd | unanswerable | 100 | 500 | — | — | — | — | — | — | 1.770 | 2.811 | 0 |
| qmd | long pages | 120 | 600 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.840 | 3.138 | 0 |
| qmd | short pages | 480 | 2400 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.912 | 3.091 | 0 |
| qmd | early evidence | 45 | 225 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.737 | 3.146 | 0 |
| qmd | late evidence | 55 | 275 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.927 | 3.192 | 0 |

Long pages exceed 400 characters. Early and late evidence split answerable questions on long pages. Late means at least one required quote starts after the first 400 characters.

Latency includes attempted calls and timeouts. Skipped requests stay in the quality counts.

Ranking scores use 500 answerable questions. 0 require more than five sources. All@5 requires all relevant documents. Quotes@5 requires the annotated text from every relevant document in the returned passages. A dash marks an unavailable measure.

## Negative controls

| Engine | Questions | Requests | False positives | Empty | Inconclusive |
|---|---:|---:|---:|---:|---:|
| second | 100 | 500 | 500 | 0 | 0 |
| basic | 100 | 500 | 490 | 10 | 0 |
| qmd | 100 | 500 | 0 | 500 | 0 |

Counts include all measured passes. No generated answers were graded.

## Paired differences in All@5

95% percentile intervals resample whole topics or question families 2,000 times with seed 2837. Repeated measurements of a question travel together. These intervals describe variation across this workload. They omit annotation and model uncertainty.

- second minus basic 0.146, interval [0.116, 0.176], 100 groups
- second minus qmd 0.828, interval [0.798, 0.860], 100 groups
- basic minus qmd 0.682, interval [0.658, 0.706], 100 groups

## Costs

Warm queries follow a process restart, one timed cold probe and a negative control. The OS page cache stays warm. The edit probe includes an explicit rescan.

| Engine | Start ms | Index ms | Restart ms | Cold probe ms | p50 ms | p95 ms | Edit ms | Peak MiB | Auxiliary MiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| second | 498.761 | 5265.691 | 497.300 | 68.151 | 49.704 | 62.965 | 5129.627 | 64.195 | 4.293 |
| basic | 4887.940 | 91934.090 | 4373.575 | 29.494 | 8.348 | 12.869 | 912.905 | 184.402 | 11.599 |
| qmd | 146.101 | 928.138 | 129.029 | 6.470 | 1.902 | 3.101 | 90.888 | 155.629 | 3.599 |

All engines use local stdio and clean application homes. Peak memory covers the worker. Auxiliary storage excludes the Markdown input and dependencies. See the manifest for environment, versions and digests. See the JSON summary for all cutoffs and breakdowns.

## Reproduce this run

Use the revision from the manifest in the offline environment described in the runbook. Set OUTPUT to a new directory outside the checkout. For peer runs set TOOLS to the installed libraries. For LongMemEval-S set SOURCE to the pinned file.

```sh
.venv/bin/python -m benchmarks.retrieval.run --suite held-out --style natural --repeats 5 --engines second basic qmd --tools "$TOOLS" --out "$OUTPUT"
```
