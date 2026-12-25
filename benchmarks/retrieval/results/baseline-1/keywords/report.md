# Retrieval measurements · held-out · keywords

600 distinct questions, 5 measured passes per engine. Each request permits 5 ranked results and 2,000 characters.

Scores measure retrieved sources. A negative counts any returned result as a false positive. Errors stay in the denominator. An empty response during a failure is inconclusive.

| Engine | Slice | Questions | Attempts | Hit@1 | Recall@5 | All@5 | nDCG@5 | MRR@5 | Quotes@5 | p50 ms | p95 ms | Errors |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| second | Overall | 600 | 3000 | 0.322 | 0.568 | 0.530 | 0.446 | 0.423 | 0.482 | 35.981 | 46.913 | 0 |
| second | exact | 100 | 500 | 0.660 | 0.850 | 0.850 | 0.766 | 0.737 | 0.790 | 35.165 | 45.329 | 0 |
| second | multi_page | 100 | 500 | 0.430 | 0.550 | 0.360 | 0.488 | 0.553 | 0.290 | 35.113 | 45.572 | 0 |
| second | multilingual | 100 | 500 | 0.140 | 0.470 | 0.470 | 0.295 | 0.238 | 0.450 | 38.739 | 50.956 | 0 |
| second | paraphrase | 100 | 500 | 0.210 | 0.430 | 0.430 | 0.327 | 0.292 | 0.400 | 35.671 | 45.317 | 0 |
| second | superseded | 100 | 500 | 0.170 | 0.540 | 0.540 | 0.356 | 0.296 | 0.480 | 36.712 | 46.991 | 0 |
| second | unanswerable | 100 | 500 | — | — | — | — | — | — | 35.179 | 45.562 | 0 |
| second | long pages | 120 | 600 | 0.310 | 0.505 | 0.460 | 0.414 | 0.402 | 0.220 | 36.606 | 48.164 | 0 |
| second | short pages | 480 | 2400 | 0.325 | 0.584 | 0.547 | 0.454 | 0.429 | 0.547 | 35.845 | 46.630 | 0 |
| second | early evidence | 45 | 225 | 0.289 | 0.522 | 0.489 | 0.426 | 0.406 | 0.489 | 37.159 | 48.225 | 0 |
| second | late evidence | 55 | 275 | 0.327 | 0.491 | 0.436 | 0.403 | 0.398 | 0.000 | 36.896 | 48.762 | 0 |
| basic | Overall | 600 | 3000 | 0.182 | 0.271 | 0.254 | 0.222 | 0.218 | 0.230 | 2.854 | 3.690 | 0 |
| basic | exact | 100 | 500 | 0.330 | 0.370 | 0.370 | 0.353 | 0.347 | 0.330 | 2.852 | 3.625 | 0 |
| basic | multi_page | 100 | 500 | 0.180 | 0.095 | 0.010 | 0.114 | 0.180 | 0.010 | 2.794 | 3.581 | 0 |
| basic | multilingual | 100 | 500 | 0.160 | 0.540 | 0.540 | 0.338 | 0.273 | 0.490 | 3.099 | 3.917 | 0 |
| basic | paraphrase | 100 | 500 | 0.070 | 0.080 | 0.080 | 0.076 | 0.075 | 0.070 | 2.795 | 3.569 | 0 |
| basic | superseded | 100 | 500 | 0.170 | 0.270 | 0.270 | 0.231 | 0.217 | 0.250 | 2.890 | 3.761 | 0 |
| basic | unanswerable | 100 | 500 | — | — | — | — | — | — | 2.762 | 3.588 | 0 |
| basic | long pages | 120 | 600 | 0.170 | 0.265 | 0.240 | 0.208 | 0.206 | 0.120 | 2.880 | 3.737 | 0 |
| basic | short pages | 480 | 2400 | 0.185 | 0.273 | 0.258 | 0.226 | 0.221 | 0.258 | 2.849 | 3.680 | 0 |
| basic | early evidence | 45 | 225 | 0.133 | 0.278 | 0.267 | 0.200 | 0.182 | 0.267 | 2.939 | 3.674 | 0 |
| basic | late evidence | 55 | 275 | 0.200 | 0.255 | 0.218 | 0.214 | 0.226 | 0.000 | 2.886 | 3.839 | 0 |
| qmd | Overall | 600 | 3000 | 0.208 | 0.299 | 0.278 | 0.249 | 0.248 | 0.266 | 0.863 | 2.245 | 0 |
| qmd | exact | 100 | 500 | 0.400 | 0.410 | 0.410 | 0.406 | 0.405 | 0.390 | 0.877 | 1.689 | 0 |
| qmd | multi_page | 100 | 500 | 0.230 | 0.125 | 0.020 | 0.149 | 0.230 | 0.020 | 0.776 | 1.409 | 0 |
| qmd | multilingual | 100 | 500 | 0.140 | 0.510 | 0.510 | 0.311 | 0.247 | 0.490 | 1.958 | 2.888 | 0 |
| qmd | paraphrase | 100 | 500 | 0.080 | 0.100 | 0.100 | 0.093 | 0.090 | 0.100 | 0.757 | 1.587 | 0 |
| qmd | superseded | 100 | 500 | 0.190 | 0.350 | 0.350 | 0.288 | 0.266 | 0.330 | 1.118 | 2.294 | 0 |
| qmd | unanswerable | 100 | 500 | — | — | — | — | — | — | 0.774 | 1.638 | 0 |
| qmd | long pages | 120 | 600 | 0.200 | 0.250 | 0.220 | 0.221 | 0.232 | 0.160 | 0.901 | 2.294 | 0 |
| qmd | short pages | 480 | 2400 | 0.210 | 0.311 | 0.292 | 0.256 | 0.252 | 0.292 | 0.859 | 2.230 | 0 |
| qmd | early evidence | 45 | 225 | 0.178 | 0.256 | 0.244 | 0.211 | 0.204 | 0.244 | 0.943 | 2.617 | 0 |
| qmd | late evidence | 55 | 275 | 0.218 | 0.245 | 0.200 | 0.229 | 0.255 | 0.091 | 0.932 | 2.250 | 0 |

Long pages exceed 400 characters. Early and late evidence split answerable questions on long pages. Late means at least one required quote starts after the first 400 characters.

Latency includes attempted calls and timeouts. Skipped requests stay in the quality counts.

Ranking scores use 500 answerable questions. 0 require more than five sources. All@5 requires all relevant documents. Quotes@5 requires the annotated text from every relevant document in the returned passages. A dash marks an unavailable measure.

## Negative controls

| Engine | Questions | Requests | False positives | Empty | Inconclusive |
|---|---:|---:|---:|---:|---:|
| second | 100 | 500 | 500 | 0 | 0 |
| basic | 100 | 500 | 130 | 370 | 0 |
| qmd | 100 | 500 | 165 | 335 | 0 |

Counts include all measured passes. No generated answers were graded.

## Paired differences in All@5

95% percentile intervals resample whole topics or question families 2,000 times with seed 2837. Repeated measurements of a question travel together. These intervals describe variation across this workload. They omit annotation and model uncertainty.

- second minus basic 0.276, interval [0.234, 0.318], 100 groups
- second minus qmd 0.252, interval [0.212, 0.294], 100 groups
- basic minus qmd -0.024, interval [-0.044, -0.002], 100 groups

## Costs

Warm queries follow a process restart, one timed cold probe and a negative control. The OS page cache stays warm. The edit probe includes an explicit rescan.

| Engine | Start ms | Index ms | Restart ms | Cold probe ms | p50 ms | p95 ms | Edit ms | Peak MiB | Auxiliary MiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| second | 557.563 | 5212.641 | 511.705 | 62.493 | 35.981 | 46.913 | 4922.892 | 58.902 | 4.293 |
| basic | 4908.900 | 85811.261 | 4294.497 | 28.287 | 2.854 | 3.690 | 1038.517 | 186.855 | 11.509 |
| qmd | 144.748 | 939.697 | 123.140 | 7.454 | 0.863 | 2.245 | 97.912 | 155.121 | 3.567 |

All engines use local stdio and clean application homes. Peak memory covers the worker. Auxiliary storage excludes the Markdown input and dependencies. See the manifest for environment, versions and digests. See the JSON summary for all cutoffs and breakdowns.

## Reproduce this run

Use the revision from the manifest in the offline environment described in the runbook. Set OUTPUT to a new directory outside the checkout. For peer runs set TOOLS to the installed libraries. For LongMemEval-S set SOURCE to the pinned file.

```sh
.venv/bin/python -m benchmarks.retrieval.run --suite held-out --style keywords --repeats 5 --engines second basic qmd --tools "$TOOLS" --out "$OUTPUT"
```
