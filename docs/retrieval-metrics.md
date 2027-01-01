# Reading retrieval reports

Run these commands from the checkout. The defaults use disposable synthetic
pages and make no requests to an embedding provider.

```sh
uv run --locked python scripts/eval_recall.py
uv run --locked python scripts/eval_daily_recall.py
uv run --locked python scripts/eval_semantic.py --mode fixture
```

The recall command also runs the daily check. A report includes queries,
expected paths, expected terms and returned paths. Keep reports from
explicit vaults private. The scorer never copies page text or snippets
into the report.

## When fast recall withholds a match

Suppose a note says “Lantern Hill visitors enter through the north door.”
Ask `What is the admission price for Lantern Hill?` with fast
`recall_context`. With just that note and no semantic results, the
response leaves `recommended_context` and `related_context` empty.
Look for this entry inside `retrieval_selection` in either response size.

```json
{"abstention": {"reason": "missing_detail", "detail": "price"}}
```

Try `Lantern Hill` with the same filters to browse. A second note saying
“Lantern Hill entry is free” keeps the normal ranking. A clue can be
wrong or refer to something else. Check the source before answering.
The check covers only the eligible pages selected for this request.
Another page may still hold the answer. Recent pages remain available
for browsing. Personal records and attributed reports keep their separate
rules. A degraded lookup is inconclusive.

The check handles simple English questions ending in a question mark
about a year, date, time, frequency, duration, weight, price, rate,
count, model, email address or phone number. It considers titles and
full bodies of recommendations and related pages before verification.
It looks for a possible value and subject words on the same page.
At least one subject word must match. A page needs at least half as
many matching subject words as the best match, up to three. For “What
does Holly Cafe charge for lunch?” a page must also mention a word from
“Holly Cafe”. A year by itself cannot supply a phone number or opening
time. For some counts the check also looks for the object or action
being counted and discounts dates such as “in 2023”.
Short answers and paraphrases can be missed.

Keyword searches, balanced recall, semantic matches, conflicts and
internal lookups for answer verification keep their ordinary candidates.
For a renamed project, a matching older title can identify the subject
through the revision links in the same scope. Only the selected pages
can supply the value. This keeps an expired price from standing in for
today's price. Requests for earlier versions keep their normal results
when an earlier page matched the search.
The check also steps aside for compound questions it recognizes, queries
over 400 characters, non-ASCII letters in the question or candidate text,
and more than 128,000 characters of candidate text. It uses pages
already read for ranking and makes no additional model requests.
The [abstention comparison](../benchmarks/retrieval/results/abstention-1/README.md)
measures how often this helped and how many unsupported results remain.

## What a recommendation shows

After ranking and verification, `recall_context` looks for a passage that
fits in the first 400 characters a short reader might use. It favors
distinct query words close together in one sentence. Exact details
outweigh words shared by most results or repeated in the title. With
another exact clue, a related word form such as “tickets” for “ticket”
can break a tie. Only a small set of common count nouns matches by adding
or removing a final “s”. Equal scores favor the earlier passage.

If a shared name in the question matches the heading, a distinctive
heading word can break a tie. It takes two such words together to outweigh
a shared query word by itself. For example, a question in
Spanish about Moss Inlet can bring the English rule about tickets into
view on a page titled “Ferry tickets at Moss Inlet”. A closing reference
to the title or a shared name alone is weak evidence. A lookup for the
name itself still searches for that name. These rules can miss a
paraphrase or a qualification farther away. See the
[measured gains and losses](../benchmarks/retrieval/results/excerpts-2/README.md)
on the shared synthetic notes.

For a long snippet that was scored, `snippet_start` counts Unicode
characters skipped in the original retrieved text, which may include
a heading. Zero means the opening was kept. Use this offset only within the
retrieved snippet. When the start moves, the response sets
`snippet_truncated` and preserves the rest of the snippet verbatim.
Compact mode shows up to 480 characters from the same start and may
include a separately screened `additional_excerpt`. Read the original
page with `read_page` to check conditions and dates. Use the supplied
hash when available.

The [shared benchmark](../benchmarks/retrieval/runbook.md) measures exact
supporting quotes within 400 characters per rank. The `excerpt_terms_at_k`
metric below uses the returned passages without that additional cutoff.
`expected_terms_at_1` checks the full page.

## Migrate to schema version 2

Check `schema_version` before comparing runs. In unversioned reports,
`recall_at_1` counted any relevant first result. Use `hit_at_1` for that
measure. The old `recall_at_3` and case field `hit_at_k` counted a hit
anywhere in the requested limit, even when that limit differed from three.
Read the original `limit` and use the corresponding `hit_at_*` field.
Document recall cannot be reconstructed from that aggregate alone.

The default request grew from three results to five. Use `--limit 3` for
the original fast or semantic request size. Reports include cutoffs 1, 3
and 5 within the requested budget, plus the limit itself. A response with
fewer hits than requested still counts at every measured cutoff. Duplicates
consume their original positions.

| Field at k = 3 | Meaning for one answerable question |
| --- | --- |
| `hit_at_3` | At least one expected path appears in the first three results. |
| `recall_at_3` | Distinct expected paths found in those results divided by all distinct expected paths. |
| `coverage_at_3` | Every required path appears. All paths in `expected_paths` are required. |
| `reciprocal_rank_at_3` | One divided by the first relevant rank, or zero if the first three results miss. |
| `excerpt_terms_at_3` | Every expected phrase occurs in a returned `snippet` or `additional_excerpt` from a relevant path. Case and whitespace are normalized. A phrase cannot cross passages. |

For example, with required pages A and B, a ranking of C, C, D, A, A
scores zero on all four ranking metrics at three. At five it gets a hit,
0.5 recall, zero coverage and 0.25 reciprocal rank. Replacing the last
A with B gives full recall and coverage without changing the first hit.

Dataset scores average questions equally. `mrr_at_3` averages
`reciprocal_rank_at_3`. The short names `mrr` and `reciprocal_rank` use the
requested limit. `answerable_count` gives the ranking denominator.
Only questions with terms enter the two term measures (`term_case_count`).
An empty denominator produces JSON `null`.

`expected_terms_at_1` checks the full page at rank one if it is relevant.
It accepts each phrase literally or all of its word tokens. Version 2
uses Unicode word tokens in place of the ASCII fallback. Both measures
respect word boundaries, so `invalid embeddings` cannot supply
`valid embeddings`. Recheck custom fixtures that depended on substring
matches or dropped non-Latin words. The excerpt measure uses only the
returned passages.
A page can pass the release check while the agent still lacks the wording
it needs. Neither check establishes whether a generated answer is true.

## Negative controls and release checks

Use `"expected_paths": []` with no terms for an unanswerable question.
The `no_answer` object counts queries separately. A nonempty result list is
a false positive. An empty list counts as a retrieval abstention unless
fast recall reports degradation, in which case the result is inconclusive.
These counts describe retrieval only. The scripts do not ask a model to
answer. Exceptions fail the run.

Top-level metrics describe the complete first dataset so the counts match
the displayed cases. Previous versions took the minimum across runs,
including smaller subsets. Inspect each entry in `datasets` to compare runs.
The overall `passed` flag requires every nonempty run to pass. An empty
suite fails. For fast and semantic checks, Hit@1, hit at the requested
limit, MRR and the full-page term check must each reach 1.0 where measured.
Every negative control must abstain. Semantic checks also require matching
embedding lineage and case counts. Document recall and excerpt metrics
are diagnostic.

The daily suite keeps its own stricter multi-page rule. It requires all
specified paths by each case's original cutoff and checks for excluded
sources across the recommended, recent and related results.
