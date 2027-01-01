# Changelog

## Unreleased

### Fewer unsupported search results

Fast local recall can now leave recommendations empty when the notes
mention a subject but lack the requested detail. For example, the gate
location alone cannot tell you the entrance fee. The response explains
the gap. Retry with the subject keywords and the same filters to browse.

The check covers a limited set of direct English questions. It can miss
paraphrases or accept an unrelated value. Open the source before using
a result. No storage migration or new model is required.

## [0.9.0](https://github.com/pcristin/second-brain-mcp/releases/tag/v0.9.0) · 2027-01-01

Second Brain is a local MCP server for a Git-backed Markdown vault. You
can record a decision in one client and open the evidence in another.
Search and the disposable demo work without a model API key.

### Trace a decision back to its source

- In the local viewer, open a decision, choose a date and read the
  paragraph that applied then. Try May 31 and June 1, 2026 in the Moon
  Garden demo to see the change from triangular markers to ribbed clips.
- A project briefing can show two incompatible current claims together
  with both citations. Disputed statements stay out of current decisions.
  This covers explicit records and a short list of opposite states in
  standalone English sentences. It can miss nuanced disagreements.
- A read pinned to an older digest returns `source_changed` if the page
  has changed. Refresh the citation before relying on the new text.

### Find supporting words in longer notes

Search can select a passage deeper in the page when a project name
repeats. In the synthetic comparison, 405 of 500 answerable questions
returned all required quotes, up from 402. The same 414 questions
returned all required pages. The improvement is small and the interval
includes zero. Search still returned results for all 100 unanswerable
questions. Check the cited words before treating a result as evidence.

Optional project verification can check an eligible note longer than
12,000 bytes through the external verifier. It keeps the full text,
including corrections near the end. Provider limits, restricted evidence
and low confidence can still leave a decision unverified. Verification
is off by default. Enabling it can send eligible source text to a provider
and incur charges.

### Set up or upgrade

Use Git, Python 3.12 and uv. From the application directory, run
`uv run --locked python scripts/setup_agent.py demo` for an example in
a disposable vault. The offline Markdown folder preview reports
duplicate titles and ambiguous links without importing files. Local
diagnostics can check an existing installation before connecting a client.

Back up the application and vault separately. Test the restore on a copy
and preserve the current OAuth state. Startup leaves storage migration
to a separate, reviewed step. If you need a migration, inspect its ordered
plan and supply the preview ID when applying it. For rollback, retain the
previous checkout and reconcile later writes before switching vaults.
The source archive contains application files only. Use a full Git clone
for the upgrade rehearsal and history-based recovery.
