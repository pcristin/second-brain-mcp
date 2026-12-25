# Retrieval measurements · held-out · natural

600 distinct questions, 5 measured passes per engine. Each request permits 5 ranked results and 2,000 characters.

Scores measure retrieved sources. A negative counts any returned result as a false positive. Errors stay in the denominator. An empty response during a failure is inconclusive.

| Engine | Slice | Questions | Attempts | Hit@1 | Recall@5 | All@5 | nDCG@5 | MRR@5 | Quotes@5 | p50 ms | p95 ms | Errors |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| second | Overall | 600 | 3000 | 0.616 | 0.839 | 0.828 | 0.729 | 0.703 | 0.746 | 49.777 | 62.304 | 0 |
| second | exact | 100 | 500 | 0.990 | 1.000 | 1.000 | 0.996 | 0.995 | 0.900 | 50.299 | 62.419 | 0 |
| second | multi_page | 100 | 500 | 0.940 | 0.945 | 0.890 | 0.924 | 0.970 | 0.760 | 51.617 | 62.195 | 0 |
| second | multilingual | 100 | 500 | 0.210 | 0.620 | 0.620 | 0.404 | 0.334 | 0.580 | 46.842 | 59.889 | 0 |
| second | paraphrase | 100 | 500 | 0.530 | 0.750 | 0.750 | 0.644 | 0.609 | 0.680 | 50.577 | 62.433 | 0 |
| second | superseded | 100 | 500 | 0.410 | 0.880 | 0.880 | 0.676 | 0.607 | 0.810 | 49.637 | 63.635 | 0 |
| second | unanswerable | 100 | 500 | — | — | — | — | — | — | 49.515 | 61.224 | 0 |
| second | long pages | 120 | 600 | 0.570 | 0.750 | 0.740 | 0.667 | 0.646 | 0.330 | 50.845 | 64.003 | 0 |
| second | short pages | 480 | 2400 | 0.627 | 0.861 | 0.850 | 0.744 | 0.717 | 0.850 | 49.533 | 61.875 | 0 |
| second | early evidence | 45 | 225 | 0.600 | 0.733 | 0.733 | 0.666 | 0.643 | 0.733 | 51.000 | 60.776 | 0 |
| second | late evidence | 55 | 275 | 0.545 | 0.764 | 0.745 | 0.668 | 0.648 | 0.000 | 51.023 | 64.795 | 0 |
| basic | Overall | 600 | 3000 | 0.540 | 0.685 | 0.682 | 0.612 | 0.592 | 0.616 | 8.466 | 13.342 | 0 |
| basic | exact | 100 | 500 | 0.990 | 1.000 | 1.000 | 0.995 | 0.993 | 0.900 | 9.158 | 12.553 | 0 |
| basic | multi_page | 100 | 500 | 0.960 | 0.985 | 0.970 | 0.968 | 0.980 | 0.840 | 10.189 | 14.042 | 0 |
| basic | multilingual | 100 | 500 | 0.170 | 0.660 | 0.660 | 0.402 | 0.318 | 0.630 | 8.577 | 15.395 | 0 |
| basic | paraphrase | 100 | 500 | 0.580 | 0.780 | 0.780 | 0.696 | 0.667 | 0.710 | 8.680 | 11.639 | 0 |
| basic | superseded | 100 | 500 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 4.445 | 5.703 | 0 |
| basic | unanswerable | 100 | 500 | — | — | — | — | — | — | 8.167 | 11.553 | 0 |
| basic | long pages | 120 | 600 | 0.470 | 0.620 | 0.610 | 0.547 | 0.531 | 0.280 | 8.344 | 13.127 | 0 |
| basic | short pages | 480 | 2400 | 0.557 | 0.701 | 0.700 | 0.628 | 0.607 | 0.700 | 8.489 | 13.374 | 0 |
| basic | early evidence | 45 | 225 | 0.467 | 0.622 | 0.622 | 0.544 | 0.521 | 0.622 | 8.300 | 13.274 | 0 |
| basic | late evidence | 55 | 275 | 0.473 | 0.618 | 0.600 | 0.550 | 0.539 | 0.000 | 8.616 | 13.346 | 0 |
| qmd | Overall | 600 | 3000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.937 | 3.166 | 0 |
| qmd | exact | 100 | 500 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 2.202 | 3.373 | 0 |
| qmd | multi_page | 100 | 500 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 2.477 | 3.589 | 0 |
| qmd | multilingual | 100 | 500 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.244 | 2.329 | 0 |
| qmd | paraphrase | 100 | 500 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.886 | 2.812 | 0 |
| qmd | superseded | 100 | 500 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.906 | 2.948 | 0 |
| qmd | unanswerable | 100 | 500 | — | — | — | — | — | — | 1.820 | 2.783 | 0 |
| qmd | long pages | 120 | 600 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.875 | 3.191 | 0 |
| qmd | short pages | 480 | 2400 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.949 | 3.163 | 0 |
| qmd | early evidence | 45 | 225 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.825 | 3.234 | 0 |
| qmd | late evidence | 55 | 275 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 1.875 | 3.349 | 0 |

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
| second | 581.445 | 5322.578 | 586.702 | 68.947 | 49.777 | 62.304 | 4952.017 | 64.055 | 4.293 |
| basic | 5374.002 | 91074.747 | 4178.183 | 33.995 | 8.466 | 13.342 | 954.240 | 187.152 | 11.607 |
| qmd | 161.365 | 1044.871 | 135.708 | 6.646 | 1.937 | 3.166 | 102.972 | 154.938 | 3.846 |

All engines use local stdio and clean application homes. Peak memory covers the worker. Auxiliary storage excludes the Markdown input and dependencies. See the manifest for environment, versions and digests. See the JSON summary for all cutoffs and breakdowns.

## Reproduce this run

Use the revision from the manifest in the offline environment described in the runbook. Set OUTPUT to a new directory outside the checkout. For peer runs set TOOLS to the installed libraries. For LongMemEval-S set SOURCE to the pinned file.

```sh
.venv/bin/python -m benchmarks.retrieval.run --suite held-out --style natural --repeats 5 --engines second basic qmd --tools "$TOOLS" --out "$OUTPUT"
```
