# Schema

## Wiki Page Front Matter

```yaml
---
title: Page title
type: goal|project|person|decision|idea|concept|source|query|retro|overview|log
status: active|paused|blocked|done|draft|resolved|archived|unknown
privacy: public|personal|sensitive
created: YYYY-MM-DD
updated: YYYY-MM-DD
sources: []
confidence: high|medium|low
review_required: false
speaker: user
speaker_role: owner
scope: global
observed_at: ISO-8601
valid_from: YYYY-MM-DD
valid_until: YYYY-MM-DD
supersedes: []
superseded_by: []
source_uri: https://example.test/evidence
trust_zone: protected|canonical|reviewed|external|untrusted
retention: permanent|standard|ephemeral|30d
lineage_parent: wiki/path/to/parent.md
---
```

The provenance, temporal, trust, retention, and lineage fields are optional for
older pages. New `save_memory` and `capture_memory` writes populate safe
defaults. Caller-supplied values are authoritative and validated before model
classification.

An effective interval includes `valid_from` and excludes `valid_until`.
Dates and naive timestamps use UTC. `update_memory` records the previous
and next wiki paths in `supersedes` and `superseded_by` respectively.
The [browser](docs/configuration.md#check-which-decision-applied) accepts
exact paths such as `wiki/decisions/markers.md`, including single paths
and lists. A dated replacement can supply the previous decision's missing
end. A creation date never supplies a missing start.

## Structured Claims

Canonical pages may include deterministic claim records:

````markdown
## Structured Claims
```json
[
  {
    "subject": "Orchard Lab",
    "relation": "prefers",
    "value": "weekly greenhouse reports",
    "confidence": 0.95,
    "valid_from": "2025-02-15",
    "valid_until": "",
    "observed_at": "2025-02-15T10:00:00+00:00",
    "scope": "communication"
  }
]
```
````

The JSON block is optional. Conservative sentence and wikilink extraction
supplements it. Markdown remains canonical; extracted claims and edges can be
deleted and rebuilt.

### Inspect a disagreement

In `project_briefing`, check `conflicts` before relying on a decision. Each
group holds statements about the same subject and relation in one exact scope
at the requested time. Follow each item's `citation_ids` to its file digest
and original lines. A structured item quotes the complete JSON object, even
when several objects share one line. The briefing withholds disputed values
from `current_decisions`. A newer date alone cannot settle a disagreement.

For example, two active decision pages in the same scope might say
“Garden gate is enabled.” and “Garden gate is disabled.” A limit of one
still returns both sides of that group. If the second decision explicitly
replaces the first effective June 1, the first applies through May 31.

Use structured claims for multilingual or detailed evidence. For prose,
the extra check recognizes a small set of direct English opposites in
standalone declarations. It skips qualified paragraphs, code examples and
lists of tools a project uses. An empty list does not establish agreement.
If a cited file changes during the read, refresh the briefing. Inspecting
a disagreement never edits either page.

## Conventions

- Use `[[wikilinks]]` for wiki graph links. Prefer links back to `[[Wiki Index]]` and the relevant folder index.
- `save_memory` creates dated pages under the matching wiki folder, updates `wiki/index.md` and the folder `index.md`, and conservatively returns the existing path for duplicate title/date/type saves.
- `recall_context` is the preferred thread-start lookup tool. `mode=fast` is the default local-only path and may use an already-cached query embedding. `mode=balanced` runs local and semantic retrieval concurrently under a default 8-second OpenAI deadline, with bounded reranking and local-result degradation. It groups ranked pages into `recommended_context`, `recent_context`, `related_context`, and `missing_signals`, and reports mode, degradation, stage timing, cache, and reranker metadata.
- `capture_memory` is the autonomous write path when both OpenAI and write tools are enabled. Caller-supplied structured fields are authoritative. `source_paths` accepts repository-relative local paths; `source_uris` accepts HTTP(S) evidence. The deprecated `sources` compatibility field is still accepted. Captures return one of `created`, `appended`, `routed_review`, `rejected_validation`, or `system_failure`.
- `capture_memory` appends a `## Capture Update <timestamp>` section when OpenAI selects an exact same-day/title/type duplicate, preserving new context instead of dropping it.
- `ingest_source` stores raw source text under `raw/sources/` or `raw/inbox/`, creates or updates a deterministic `wiki/sources/YYYY-MM-DD-slug.md` summary, updates indexes/log, and never calls external LLMs.
- OpenAI-backed tools are runtime-gated by `--enable-openai`. `OPENAI_API_KEY` is read from the process environment only when those tools are used.
- Embedding defaults are `text-embedding-3-large` with `1536` dimensions. Override with `SECOND_BRAIN_EMBEDDING_MODEL` and `SECOND_BRAIN_EMBEDDING_DIMENSIONS`.
- Retrieval index lives at `.second-brain-cache/retrieval.sqlite3`.
- Retrieval tables include `documents`, `chunks`, `chunk_embeddings`, `query_embeddings`, and `chunk_fts`.
- Memory-intelligence tables include `memory_claims`, `claim_provenance`, `memory_entities`, `entity_aliases`, `memory_edges`, `memory_pages`, `memory_lifecycle_events`, and `memory_tombstones`.
- The retrieval database stores derived canonical wiki metadata, heading-based chunks, SQLite FTS rows, float32 chunk embedding blobs, hash-keyed query embeddings, typed relationships, claim validity/observation times, private-safe provenance hashes, lifecycle receipts, and content-free tombstones. `query_embeddings` never stores raw query text, retains no more than 512 rows for 30 days, is populated only by balanced recall, and survives retrieval rebuilds.
- Default FTS, semantic, graph, answer, and recall paths index only Markdown under `wiki/`. Both `raw/sources/` and `raw/inbox/` are excluded. `search_sources` is the explicit evidence-only boundary for searchable raw sources.
- `hybrid_search_wiki` and `recall_context` use reciprocal rank fusion over available lexical, semantic, generalized entity, typed graph, recency, lifecycle, and title signals instead of fixed raw-score weighting.
- This database is derived from Markdown, ignored by Git, and is not canonical memory.
- Metrics are append-only derived operations data with a rolling 1,000-call reporting window. Health summaries expose p50/p95/p99 latency, capture outcomes, recall degradations, query-cache status, and reranker status without raw query or capture content.
- `consolidate_memories` records reversible `consolidated_into` lineage on every source. `retract_memory` stores only a hash of the reason and preserves the previous status. `restore_memory` removes retraction metadata. `forget_memory` requires a content-bound confirmation digest; protected goals/people require an additional explicit authorization flag. Tombstones contain hashes and scalar classification only, never deleted content or raw reasons.
- Current-valid claim rows are checked before legacy page-level contradiction fallback, preventing expired or retracted claims from causing false conflicts.
- Concept drafting is explicit-route only: `draft_concepts_from_source` defaults to reviewable output without writes, while `route=review` and `route=memory` require write tools and route through `append_review` or `save_memory`.
- Keep source summaries in `wiki/sources/` after sanitizing sensitive material.
- Put unresolved additions in `reviews/inbox.md`.
- Resolve reviewed notes through the narrow review workflow before promoting them into the relevant wiki folder.
- Run `tools/lint-wiki` to check frontmatter, titles, broken wikilinks, source references, public sensitive markers, empty sections, and orphan pages.
- Verify server changes with `python3 -m unittest discover -s tests -q`, `python3 scripts/eval_memory_p1.py`, `python3 scripts/check_source_size.py`, `./tools/lint-wiki`, and `./tools/check-sensitive`.
