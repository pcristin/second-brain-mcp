"""Presentation of ranked results after verification and generation checks."""

from collections import Counter, defaultdict, deque
import re
from typing import Any
import unicodedata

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
_FOCUS = 400
# Common question words can obscure the subject of a passage. Ignore them
# only when choosing an excerpt, without changing retrieval or ranking.
_QUESTION_WORDS = frozenset(
    "can could should would will have has had we us our ours you your yours me my mine "
    "he him his she her hers they them their theirs this that these those".split()
)
_TOKENS = re.compile(r"\w+|[.!?](?=\s)|[\r\n]")
_WORD_START = re.compile(r"(?<!\S)\S")
_SENTENCE_BREAK = re.compile(r"[.!?]\s|\n")


def _unaccented(word):
    return "".join(c for c in unicodedata.normalize("NFD", word) if not unicodedata.combining(c))


def _matching_span(text, terms, title, shared):
    """Find the first passage with the most distinct clues in one sentence."""
    in_title = set(search_terms(title))
    background = shared | in_title
    # An expanded index chunk may repeat the title on its own line.
    body_start = len(title) + 1 if text.startswith(title + "\n") else 0
    # Reserve space on both sides for conditions and values. Match whole
    # words in the original string so Unicode case changes cannot move offsets.
    active = deque()
    words = Counter()
    best = (0, 0)
    first = last = 0
    # For a weak match, require one complete alphabetic word to be a
    # prefix of the other (e.g. receipt/receipts or Parkplatz/Parkplätze).
    variants = defaultdict(list)
    for term in terms - background:
        if len(term) > 6 and term.isalpha():
            variants[term[:6]].append(_unaccented(term))
    fallback = None
    for match in _TOKENS.finditer(text, body_start):
        if match[0] in ".!?\r\n":
            active.clear()
            words.clear()
            continue
        term = match[0].lower()
        if term not in terms:
            if fallback is None and term[:6] in variants and term.isalpha():
                word = _unaccented(term)
                if any(word.startswith(t) or t.startswith(word) for t in variants[term[:6]]):
                    fallback = match.span()
            continue
        while active and match.end() - active[0][0] > _FOCUS // 2:
            _, old = active.popleft()
            words[old] -= 1
            if not words[old]:
                del words[old]
        active.append((match.start(), term))
        words[term] += 1
        # Names shared by most results and words in the visible title are
        # less helpful than terms that distinguish what was asked about.
        score = (len(words.keys() - background), len(words))
        if score > best:
            best = score
            first, last = active[0][0], match.end()
            if best[1] == len(terms):
                break
    # A variant needs a second, exact clue and cannot replace an exact detail.
    if not best[0] and fallback and (best[1] or terms & in_title):
        return fallback
    return first, last


def _preview_start(text, terms, title, shared):
    """Centre the match with room for conditions on either side."""
    first, last = _matching_span(text, terms, title, shared)
    if last <= _FOCUS * 3 // 4:
        return 0
    start = min(first, (first + last - _FOCUS) // 2, len(text) - _FOCUS)
    # Avoid starting midway through a sentence when a nearby break
    # still leaves context for qualifiers before the first match.
    nearby = _SENTENCE_BREAK.search(text, max(0, start - 2), min(start + 80, first - 80))
    if nearby:
        start = nearby.end()
    boundary = _WORD_START.search(text, max(0, start), first + 1)
    return boundary.start() if boundary else first


def _focused(item, terms, shared):
    """Keep the original suffix so a larger reader can continue past the preview."""
    text = item.get("snippet")
    if not text or len(text) <= _FOCUS:
        return item
    start = _preview_start(text, terms, item.get("title") or "", shared)
    if not start:
        return item
    return dict(item, snippet=text[start:], snippet_start=start, snippet_truncated=True)


def focus_recommendations(result):
    """Only change the presentation of the final recommended hits."""
    hits = result.get("recommended_context")
    # A compact projection may receive an already focused result. Do not
    # count words again after an earlier prefix has been omitted.
    if not hits or any("snippet_start" in item for item in hits):
        return
    if not any(len(item.get("snippet") or "") > _FOCUS for item in hits):
        return
    terms = set(search_terms(result.get("query", ""))) - _QUESTION_WORDS
    if not terms:
        return
    counts = Counter()
    if len(hits) > 1:
        for item in hits:
            text = f"{item.get('title', '')}\n{item.get('snippet', '')}"
            counts.update(terms.intersection(re.findall(r"\w+", text.lower())))
    shared = {word for word, count in counts.items() if count * 2 > len(hits)}
    result["recommended_context"] = [_focused(item, terms, shared) for item in hits]


def _entry(item, *, preview):
    entry = {k: v for k, v in item.items() if k not in _RANK_DETAILS and k != "snippet"}
    if preview and "snippet" in item:
        entry["snippet"] = item["snippet"][:_PREVIEW]
        if len(item["snippet"]) > _PREVIEW:
            entry["snippet_truncated"] = True
    return entry


def compact_recall(result: dict[str, Any]) -> dict[str, Any]:
    """Keep the same ordered pages, conflicts, provenance and safe read arguments."""
    output = dict(result)
    focus_recommendations(output)
    for field in ("recommended_context", "related_context", "recent_context"):
        if field in output:
            output[field] = [
                _entry(item, preview=field == "recommended_context")
                for item in output[field]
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
