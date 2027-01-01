# Preview a Markdown folder

Estimate the work to bring an existing notes folder into Second Brain. From
the application checkout on a POSIX system with Python 3.12, run the following
command with the path to the folder you want to inspect.

```sh
python3.12 -I -B scripts/preview_markdown.py --folder "$HOME/Notes"
```

The command prints JSON counts. It reads the selected folder locally and
never opens a destination vault, reads provider settings, requests a model
or follows links. It has no import or apply option. You can run it before
installing dependencies, starting a server or initializing a vault.

## Try two fictional projects

Run both commands on the [Moon Garden and Tide Lab example](../tests/fixtures/markdown-preview).

```sh
python3.12 -I -B scripts/preview_markdown.py --folder tests/fixtures/markdown-preview
python3.12 -I -B scripts/preview_markdown.py --folder tests/fixtures/markdown-preview --details
```

The count report has three eligible Markdown files, one attachment, one
duplicate title, one ambiguous link and one unresolved link. All three notes
would go through source review. One more file needs manual review for
unsupported front matter.

**Keep `--details` output local.** It adds relative paths, titles, privacy,
source types, proposed destinations, flags and line numbers for problem links.
Titles can come from headings. Neither report prints body excerpts, content
hashes or the text of problem links. The command never writes a report file.

| Input | Proposed raw location | Proposed summary under `wiki/sources/` |
| --- | --- | --- |
| `moon-garden/marker.md` | `raw/sources/YYYY-MM-DD-marker-plan.md` | `YYYY-MM-DD-marker-plan.md` |
| `moon-garden/rounds.markdown` | `raw/sources/YYYY-MM-DD-evening-rounds.md` | `YYYY-MM-DD-evening-rounds.md` |
| `tide-lab/paint.md` | `raw/inbox/YYYY-MM-DD-marker-plan.md` | `YYYY-MM-DD-marker-plan-2.md` |
| `tide-lab/tags.md` | Manual review for `tags` | None |
| `tide-lab/readings.csv` | Attachment counted without opening | None |

Both projects have a note called “Marker plan.” The two proposed summaries
stay separate. Line 3 of `rounds.markdown` needs a choice between them.
Use `[[moon-garden/marker|Marker plan]]` to identify the garden note.
The same line has a missing target. Check that reference in the original
folder. The preview leaves every link untouched.

## Read the counts

- `counts` counts eligible notes, regular attachments and reasons for manual
  review. Duplicate counts are groups among eligible notes. Titles use the
  wiki's case and whitespace normalization. Matching content means identical
  UTF-8 bodies after removing the header and trimming outer whitespace.
  Equal bodies and titles can overlap. No duplicates are merged.
- Link counts are occurrences in eligible notes. Bare names match note titles
  or file names with or without extensions. A note and an attachment with
  the same stem make a bare link ambiguous. Include the extension to
  distinguish them. Qualified paths start at the selected folder. Use
  `./` or `../` for a path relative to the referring note. A link to a
  heading on the same page resolves to that page. The preview ignores the
  heading and display label when matching other pages. Multiple matches
  are ambiguous. Missing and skipped targets are unresolved. A unique
  attachment match counts as an attachment link.
- `mapping` counts proposed raw files and summaries for an empty destination
  on a single day. The date is a placeholder. Directory entries are processed
  in sorted order. Name collisions receive numeric suffixes independently
  in each destination directory. An existing vault may need different paths.
- `review.source_reviews` includes **every** eligible note. The
  `notes_with_issues` subset has duplicates or ambiguous or missing links.
  `manual_review` counts files set aside for unsupported headers, invalid
  UTF-8 or NUL bytes, excessive size, empty content or invalid source fields.
- `skipped` counts excluded entries, including directories pruned as a unit.
  Check `unreadable` for items that changed during reading or were inaccessible.
  No skipped entry appears in local details.

## What a future import would keep

These estimates use the existing [source ingestion rules](../schema.md#conventions).
The folder supplies external evidence. It grants no authority to promote a
note, create a project or change the status of a decision.

| Field | Proposed treatment |
| --- | --- |
| `title` | Use the flat header value, then the first `# ` heading, then the file stem. Normalize whitespace and enforce the 120-character limit. |
| Body | Keep the Markdown and wiki links as source text, removing an optional UTF-8 BOM, the header and outer whitespace. |
| `source_path` | Preserve the folder-relative path for provenance. The source service defaults the URI to that path. |
| `source_type` | Lowercase a supplied scalar value or use `note`. |
| `privacy` | Default to `personal`. Public and personal sources go to `raw/sources/`. Sensitive sources go to `raw/inbox/`. |
| Dates and trust | Generate the ingestion date, content digest and a review-required external summary. Leave canonical membership and promotion to the owner. |
| Other fields and attachments | Hold unsupported notes for manual review. Attachments have no proposed import path. |

Markdown means `.md` or `.markdown`, ignoring case. The supported header
uses `---` lines and unique flat `title`, `source_type` and `privacy` fields.
Use plain scalar text or JSON double-quoted strings. Nested values, lists,
extra keys, duplicate keys, malformed headers and TOML blocks need manual
review. Wiki-link counting is an estimate for simple `[[target#heading|label]]`
and embed syntax. It skips fenced code and simple inline code. It does
not parse a full Markdown dialect, verify headings or fetch URLs.

## Limits and privacy

Use a real directory. Paths through symbolic links, hidden directories or
credential-like names are refused. During traversal the preview skips dot
entries, symbolic links, hard-linked files, special files, unsafe names,
common key and credential paths and Markdown with recognized secret markers.
These filters are conservative and cannot identify every secret. Select
only folders you intend to inspect. A file held for manual review can still
have a private name.

A Markdown file is limited to 1 MiB and its trimmed body to 1,000,000
characters. The scan stops at 25,000 entries, 128 MiB read, 48 subdirectory
levels, 100,000 wiki links, 1,024 characters per relative path or link
target, or exhaustion of the 999 candidate names for one slug. A
`preview_limit` error returns no partial report. Select a smaller folder
or shorten the affected names. For `folder_unavailable`, check the path and
read permissions. For `invalid_arguments`, check `--help`. Errors omit the
supplied path and file contents.
