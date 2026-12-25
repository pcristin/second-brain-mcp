# Retrieval measurements · longmemeval · natural

500 distinct questions, 1 measured pass per engine. Each request permits 5 ranked results and 2,000 characters.

Scores measure retrieved sources. A negative counts any returned result as a false positive. Errors stay in the denominator. An empty response during a failure is inconclusive.

| Engine | Slice | Questions | Attempts | Hit@1 | Recall@5 | All@5 | nDCG@5 | MRR@5 | Quotes@5 | p50 ms | p95 ms | Errors |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| second | Overall | 500 | 500 | 0.883 | 0.899 | 0.817 | 0.877 | 0.912 | — | 96.148 | 115.545 | 0 |
| second | abstention | 30 | 30 | — | — | — | — | — | — | 92.290 | 107.508 | 0 |
| second | knowledge-update | 72 | 72 | 0.972 | 0.986 | 0.972 | 0.969 | 0.984 | — | 95.412 | 113.680 | 0 |
| second | multi-session | 121 | 121 | 0.860 | 0.809 | 0.603 | 0.805 | 0.902 | — | 95.035 | 110.626 | 0 |
| second | single-session-assistant | 56 | 56 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | — | 106.227 | 126.195 | 0 |
| second | single-session-preference | 30 | 30 | 0.500 | 0.800 | 0.800 | 0.661 | 0.615 | — | 99.456 | 117.814 | 0 |
| second | single-session-user | 64 | 64 | 0.938 | 0.984 | 0.984 | 0.961 | 0.954 | — | 91.515 | 113.618 | 0 |
| second | temporal-reasoning | 127 | 127 | 0.866 | 0.872 | 0.772 | 0.847 | 0.891 | — | 95.821 | 109.902 | 0 |
| second | Other positives | 343 | 343 | 0.889 | 0.909 | 0.834 | 0.888 | 0.920 | — | 96.669 | 118.258 | 0 |
| basic | Overall | 500 | 500 | 0.811 | 0.832 | 0.734 | 0.806 | 0.852 | — | 51.346 | 162.367 | 0 |
| basic | abstention | 30 | 30 | — | — | — | — | — | — | 50.375 | 172.190 | 0 |
| basic | knowledge-update | 72 | 72 | 0.958 | 0.847 | 0.722 | 0.863 | 0.965 | — | 47.458 | 168.173 | 0 |
| basic | multi-session | 121 | 121 | 0.826 | 0.776 | 0.570 | 0.776 | 0.879 | — | 51.346 | 160.255 | 0 |
| basic | single-session-assistant | 56 | 56 | 0.911 | 0.929 | 0.929 | 0.922 | 0.920 | — | 57.499 | 167.656 | 0 |
| basic | single-session-preference | 30 | 30 | 0.467 | 0.700 | 0.700 | 0.601 | 0.567 | — | 52.929 | 155.524 | 0 |
| basic | single-session-user | 64 | 64 | 0.812 | 0.938 | 0.938 | 0.872 | 0.851 | — | 48.250 | 154.196 | 0 |
| basic | temporal-reasoning | 127 | 127 | 0.748 | 0.811 | 0.717 | 0.765 | 0.802 | — | 52.775 | 164.716 | 0 |
| basic | Other positives | 343 | 343 | 0.834 | 0.839 | 0.741 | 0.820 | 0.871 | — | 51.236 | 160.940 | 0 |
| qmd | Overall | 500 | 500 | 0.143 | 0.115 | 0.081 | 0.121 | 0.147 | — | 3.919 | 6.855 | 0 |
| qmd | abstention | 30 | 30 | — | — | — | — | — | — | 3.391 | 6.673 | 0 |
| qmd | knowledge-update | 72 | 72 | 0.444 | 0.319 | 0.181 | 0.347 | 0.451 | — | 4.140 | 8.156 | 0 |
| qmd | multi-session | 121 | 121 | 0.066 | 0.037 | 0.008 | 0.044 | 0.070 | — | 3.577 | 5.854 | 0 |
| qmd | single-session-assistant | 56 | 56 | 0.018 | 0.018 | 0.018 | 0.018 | 0.018 | — | 4.808 | 7.968 | 0 |
| qmd | single-session-preference | 30 | 30 | 0.067 | 0.100 | 0.100 | 0.088 | 0.083 | — | 4.001 | 7.502 | 0 |
| qmd | single-session-user | 64 | 64 | 0.312 | 0.312 | 0.312 | 0.312 | 0.312 | — | 3.800 | 6.533 | 0 |
| qmd | temporal-reasoning | 127 | 127 | 0.031 | 0.020 | 0.000 | 0.023 | 0.035 | — | 3.897 | 6.325 | 0 |
| qmd | Other positives | 343 | 343 | 0.184 | 0.150 | 0.111 | 0.157 | 0.188 | — | 4.001 | 6.983 | 0 |

The retriever receives only the question. The as-of date stays with the reader. The Other positives row groups answerable cases outside the temporal-reasoning category. Some can still contain relative dates.

Latency includes attempted calls and timeouts. Skipped requests stay in the quality counts.

Ranking scores use 470 answerable questions. 3 require more than five sources. All@5 requires all relevant documents. Quotes@5 requires the annotated text from every relevant document in the returned passages. A dash marks an unavailable measure.

## Negative controls

| Engine | Questions | Requests | False positives | Empty | Inconclusive |
|---|---:|---:|---:|---:|---:|
| second | 30 | 30 | 30 | 0 | 0 |
| basic | 30 | 30 | 28 | 2 | 0 |
| qmd | 30 | 30 | 2 | 28 | 0 |

Counts include all measured passes. No generated answers were graded.

## Paired differences in All@5

95% percentile intervals resample whole topics or question families 2,000 times with seed 2837. Repeated measurements of a question travel together. These intervals describe variation across this workload. They omit annotation and model uncertainty.

- second minus basic 0.083, interval [0.047, 0.119], 470 groups
- second minus qmd 0.736, interval [0.698, 0.777], 470 groups
- basic minus qmd 0.653, interval [0.609, 0.696], 470 groups

### Sensitivity to shared session text

Join families linked by identical supporting dialogue after removing the date heading. Shared distractors can still correlate results.

- second minus basic 0.083, interval [0.045, 0.119], 452 groups
- second minus qmd 0.736, interval [0.695, 0.775], 452 groups
- basic minus qmd 0.653, interval [0.610, 0.697], 452 groups

## Costs

Each question uses a fresh process, directory and index. Latency measures the first search on that index. Startup, indexing and auxiliary storage are medians across histories. Peak memory is the maximum across histories.

| Engine | Start ms | Index ms | Restart ms | Cold probe ms | p50 ms | p95 ms | Edit ms | Peak MiB | Auxiliary MiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| second | 522.511 | 722.279 | — | — | 96.148 | 115.545 | — | 53.453 | 3.100 |
| basic | 4859.922 | 5474.904 | — | — | 51.346 | 162.367 | — | 173.629 | 10.246 |
| qmd | 144.339 | 105.299 | — | — | 3.919 | 6.855 | — | 81.129 | 1.909 |

All engines use local stdio and clean application homes. Peak memory covers the worker. Auxiliary storage excludes the Markdown input and dependencies. See the manifest for environment, versions and digests. See the JSON summary for all cutoffs and breakdowns.

## Reproduce this run

Use the revision from the manifest in the offline environment described in the runbook. Set OUTPUT to a new directory outside the checkout. For peer runs set TOOLS to the installed libraries. For LongMemEval-S set SOURCE to the pinned file.

```sh
.venv/bin/python -m benchmarks.retrieval.run --suite longmemeval --style natural --repeats 1 --engines second basic qmd --tools "$TOOLS" --source "$SOURCE" --out "$OUTPUT"
```
