"""Recover a byte-verified, already chunked prefix of append-heavy navigation pages."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass

from .vault_support import MAX_RETRIEVAL_CHUNK_TEXT_CHARS


@dataclass(frozen=True)
class NavigationAppend:
    chunk_resume: tuple
    previous_hash: str
    previous_end: int


def _appended_lines(text, old_hash):
    # Canonical log/index writes append complete LF-delimited lines. Verify
    # the old SHA-256 without trusting timestamps, filesystem size or a hint
    # from the writer. Larger/non-append edits go through ordinary parsing.
    raw = text.encode("utf-8")
    start = max(0, len(raw) - 16384)
    digest = hashlib.sha256(raw[:start])
    for newline in re.compile(b"\n").finditer(raw, start, len(raw) - 1):
        end = newline.end()
        digest.update(raw[start:end])
        if digest.copy().hexdigest() == old_hash:
            return raw[:end].decode(), raw[end:].decode()
        start = end
    return None


def _resume_point(previous, suffix, rows):
    if re.search(r"(?m)^\s*# ", suffix):
        return None  # The first H1 can change the title of every earlier chunk.
    stripped = suffix.lstrip("\n")
    if stripped.startswith("#"):
        # A new heading flushes any open paragraph of the original document.
        return rows, stripped, ""
    if (not suffix.startswith("- [[") or "\n\n" in suffix or "\n#" in suffix
            or not previous[:-1].rsplit("\n", 1)[-1].strip()):
        return None
    heading_at = previous.rfind("\n#")
    if heading_at < 0:
        return None
    heading, _, section = previous[heading_at + 1:].partition("\n")
    if rows[-1]["heading"] != heading.lstrip("#").strip():
        return None
    paragraph = section.rstrip().rsplit("\n\n", 1)[-1]
    if len(paragraph.strip()) <= MAX_RETRIEVAL_CHUNK_TEXT_CHARS:
        return None
    # An oversize paragraph is split greedily on whitespace. Only its final
    # chunk can take extra words. Oversize individual words flush immediately
    # and may end mid-word, so require an intact, short final word.
    last = rows[-1]["text"]
    original_word = paragraph.rsplit(None, 1)[-1]
    if last.startswith("#") or len(original_word) > 512 or original_word != last.rsplit(None, 1)[-1]:
        return None
    return rows[:-1], " ".join((last + " " + suffix).split()), rows[-1]["heading"]


def navigation_appends(database, changed_paths, texts):
    candidates = [p for p in changed_paths if (p == "wiki/log.md" or p.endswith("/index.md"))
                  and len(texts.get(p, "")) >= 32768]
    if not candidates:
        return {}
    resumes = {}
    with closing(sqlite3.connect(database)) as conn:
        manifest_row = conn.execute("SELECT value FROM index_metadata WHERE key='wiki_page_hashes'").fetchone()
        manifest = json.loads(manifest_row[0]) if manifest_row else {}
        conn.row_factory = sqlite3.Row
        for path in candidates:
            text = texts[path]
            # str.splitlines() also accepts other separators. Limit this fast
            # path to the LF convention used by the canonical append writer.
            if re.search(r"[\r\v\f\x1c-\x1e\x85\u2028\u2029]", text):
                continue
            split = _appended_lines(text, manifest.get(path))
            if split is None:
                continue
            previous, tail = split
            if previous.startswith("---\n") and "\n---\n" not in previous[4:]:
                continue
            rows = [dict(row) for row in conn.execute(
                "SELECT * FROM chunks WHERE path=? ORDER BY ordinal", (path,)
            )]
            if rows and rows[-1]["ordinal"] == len(rows) - 1:
                resume = _resume_point(previous, tail, rows)
                if resume is not None:
                    resumes[path] = NavigationAppend(resume, manifest[path], len(previous))
    return resumes
