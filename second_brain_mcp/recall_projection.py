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
_SENTENCE_BREAK = re.compile(r"""[.!?]["'”’»›)\]}]*\s|[。！？\r\n]""")
_TOKENS = re.compile(r"(\w+)|" + _SENTENCE_BREAK.pattern)
_CLOSING = """ \t\r\n.?!。！？…"'”’»)]}"""
_WORD_START = re.compile(r"(?<!\S)\S")


def _unaccented(word):
    return "".join(c for c in unicodedata.normalize("NFD", word) if not unicodedata.combining(c))


def _passage_tokens(text, title):
    # Expanded chunks can each repeat the page title. Ignore those lines
    # without renumbering matches or discarding mentions in prose.
    heading = title.casefold()
    start = 0
    for line in text.splitlines(keepends=True):
        end = start + len(line)
        if line.strip().casefold() != heading:
            yield from _TOKENS.finditer(text, start, end)
        start = end


# A final "s" alone cannot identify an English plural. Keep this reversible
# expansion limited to familiar count nouns used in personal records.
_REGULAR_NOUNS = frozenset(
    "account agreement appointment archive booking checklist commitment contact deadline "
    "decision document event file folder invoice license meeting message note payment permit "
    "plan project receipt record reference reminder renewal reservation task ticket transfer update".split()
)


def _word_forms(terms):
    """Map a surface form to one query word. Never expand numbers or identifiers."""
    long_forms = defaultdict(list)
    plurals = {}
    for term in sorted(terms, key=lambda t: (-len(t), t)):
        if not term.isalpha():
            continue
        if term in _REGULAR_NOUNS:
            plurals[term + "s"] = term
        if term.endswith("s") and term[:-1] in _REGULAR_NOUNS:
            plurals[term[:-1]] = term
        if len(term) > 6:
            long_forms[term[:6]].append((_unaccented(term), term))

    def lookup(token):
        if token in plurals:
            return plurals[token]
        if token[:6] in long_forms and token.isalpha():
            word = _unaccented(token)
            for other, term in long_forms[token[:6]]:
                # Do not reintroduce a rejected plural through prefix matching.
                if word == other + "s" or other == word + "s":
                    continue
                if word.startswith(other) or other.startswith(word):
                    return term
        return None

    return lookup


def _scoring_range(text, title, details):
    """Ignore only a complete title at the end of a longer query's evidence."""
    end = text.rstrip(_CLOSING)
    suffix = title.rstrip(_CLOSING)
    start = len(end) - len(suffix)
    if (details and suffix and start > 0 and end[start - 1].isspace()
            and end[start:].casefold() == suffix.casefold()):
        return text[:start], len(end)
    return text, len(end)


def _matching_span(text, terms, title, shared):
    """Prefer distinct exact details. Use word forms to break a tie."""
    in_title = set(search_terms(title))
    background = shared | in_title
    details = terms - background
    variant = _word_forms(details)
    # A shared name can identify a page without locating its answer. When
    # that name is in the heading, its other words can locate the topic
    # even if the question uses a different language.
    topics = set()
    if details and terms & shared & in_title:
        topics = {w for w in in_title - terms - shared - _QUESTION_WORDS if len(w) >= 4}
    anchored = bool(terms & in_title)
    text, end = _scoring_range(text, title, details)
    active = deque()
    exact, forms, heading = Counter(), Counter(), Counter()
    best = (0, 0, 0, 0, 0, 0)
    first = last = 0
    for match in _passage_tokens(text, title):
        if match[1] is None:
            active.clear()
            exact.clear()
            forms.clear()
            heading.clear()
            continue
        word = match[0].lower()
        if word in terms:
            group, term = exact, word
            anchored = True
        elif form := variant(word):
            group, term = forms, form
        elif word in topics:
            group, term = heading, word
        else:
            continue
        # Save the original Unicode offsets, with room on both sides for context.
        while active and match.end() - active[0][0] > _FOCUS // 2:
            _, counter, old = active.popleft()
            counter[old] -= 1
            if not counter[old]:
                del counter[old]
        active.append((match.start(), group, term))
        group[term] += 1
        distinct = len(exact.keys() - background)
        related = len(forms.keys() - exact.keys())
        specific = len(exact.keys() - shared) if details else 0
        topical = 0 if specific or related else len(heading)
        # A lone heading word can break a tie. Moving past a literal
        # shared clue requires two different words from the heading.
        score = (distinct, related, specific, topical >= 2, len(exact), topical)
        if score > best:
            best = score
            first, last = active[0][0], match.end()
            if len(exact) == len(terms):
                break
    # A shared proper name at the very end is a weak location hint.
    if (details and not any(best[:4]) and last == end and
            all(w.istitle() and w.lower() in shared for w in text[first:last].split())):
        return 0, 0
    # No word form or page heading alone establishes a query match.
    return (first, last) if anchored else (0, 0)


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


def _needs_focus(item):
    return "snippet_start" not in item and len(item.get("snippet") or "") > _FOCUS


def _focused(item, terms, shared):
    """Keep the original suffix so a larger reader can continue past the preview."""
    if not _needs_focus(item):
        return item
    text = item["snippet"]
    start = _preview_start(text, terms, item.get("title") or "", shared)
    if not start:
        # Compact output can reuse a selected opening without rescoring it.
        return dict(item, snippet_start=0)
    return dict(item, snippet=text[start:], snippet_start=start, snippet_truncated=True)


def focus_recommendations(result):
    """Only change the presentation of the final recommended hits."""
    hits = result.get("recommended_context")
    if not hits or not any(_needs_focus(item) for item in hits):
        return
    terms = set(search_terms(result.get("query", ""))) - _QUESTION_WORDS
    if not terms:
        return
    counts = Counter()
    if len(hits) > 1:
        clues = terms.union(*(search_terms(hit.get('title') or '') for hit in hits))
        for item in hits:
            text = f"{item.get('title', '')}\n{item.get('snippet', '')}"
            counts.update(clues.intersection(re.findall(r"\w+", text.lower())))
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
