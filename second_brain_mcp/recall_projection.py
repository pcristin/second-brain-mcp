"""Optional compact MCP projection, after verification and generation checks."""

import re
from typing import Any
from .retrieval import search_terms

_RANK_DETAILS = frozenset(
    {
        "score",
        "semantic_score",
        "lexical_score",
        "recent_score",
        "rank_signals",
        "reason",
    }
)
_EXCERPT = frozenset(
    {
        "source_excerpt",
        "original_excerpt",
        "excerpt_complete",
        "excerpt_start",
        "excerpt_end",
    }
)
_PREVIEW = 480


def _preview_start(text, terms, title):
    """Pick a single contiguous window. Prefer the opening on ties."""
    if not terms or len(text) <= _PREVIEW:
        return 0
    best_score, offset = (-1, -1), 0
    in_title = set(search_terms(title))
    # Compare overlapping windows. The middle gets a small tie breaker to
    # retain nearby conditions as well as the value after a matched key.
    last = len(text) - _PREVIEW
    for start in range(0, last + 120, 120):
        start = min(start, last)
        window = text[start : start + _PREVIEW]
        words = set()
        centre = set()
        for m in re.finditer(r"\w+", window):
            term = m[0].lower()
            if term in terms:
                words.add(term)
                if 90 <= m.start() < _PREVIEW - 90:
                    centre.add(term)
        # The title always travels alongside the preview. Prefer new evidence
        # over a second copy of the same heading or project identifier.
        score = (len(words) + len(words - in_title), len(centre))
        if score > best_score:
            best_score, offset = score, start
    if offset and last - offset < 90:
        return last
    if offset and not text[offset - 1].isspace():
        # Keep a leading word whole where possible.
        boundary = text.rfind(" ", max(0, offset - 32), offset)
        if boundary >= 0:
            offset = boundary + 1
    return offset


def _entry(item, *, preview, terms):
    entry = {k: v for k, v in item.items() if k not in _RANK_DETAILS and k != "snippet"}
    if preview and "snippet" in item:
        start = _preview_start(item["snippet"], terms, item.get("title", ""))
        entry["snippet"] = item["snippet"][start : start + _PREVIEW]
        if start:
            entry["snippet_start"] = start
        if len(item["snippet"]) > _PREVIEW:
            entry["snippet_truncated"] = True
    return entry


def compact_recall(result: dict[str, Any]) -> dict[str, Any]:
    """Keep the same ordered pages, conflicts, provenance and safe read arguments."""
    output = dict(result)
    terms = set(search_terms(result.get("query", "")))
    for field in ("recommended_context", "related_context", "recent_context"):
        if field in result:
            output[field] = [
                _entry(item, preview=field == "recommended_context", terms=terms)
                for item in result[field]
            ]
    for field in ("attributed_context", "attributed_source_context"):
        if field in result:
            output[field] = [
                {k: v for k, v in item.items() if k not in _EXCERPT}
                for item in result[field]
            ]
    if "retrieval_selection" in result:
        output["retrieval_selection"] = {
            **result["retrieval_selection"],
            "compact": True,
            "read_hint": "Previews may start mid-note. Call read_page for full conditions and dates. "
            "For unverified reports pass the supplied read_page arguments unchanged.",
        }
    return output
