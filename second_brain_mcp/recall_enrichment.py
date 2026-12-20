"""Fuse local search hints within the existing temporal and access checks."""

import re
from dataclasses import dataclass, replace

from . import local_discovery as search
from . import local_translation as translation
from . import luna_reader
from .recall_projection import _PREVIEW, _preview_start
from .retrieval import query_requests_historical_context, search_terms


def eligible(request):
    return bool(
        request.mode == "fast"
        and request.include_semantic
        and request.refresh_index
        and not (request.scope or request.page_types or request.as_of or request.tags or request.category)
        and len(request.query) <= 400
        and len(search_terms(request.query)) >= 2
        and not query_requests_historical_context(request.query)
        and luna_reader.screened(request.query)
    )


@dataclass(frozen=True)
class Hints:
    semantic: list[str]
    translated: list[str]
    russian: bool
    weak: bool = False

    def paths(self):
        return list(dict.fromkeys(self.semantic + self.translated))

    def restrict(self, eligible_paths):
        return Hints(
            [p for p in self.semantic if p in eligible_paths],
            [p for p in self.translated if p in eligible_paths],
            self.russian,
            self.weak,
        )


def discover(root, memo, request, gather, rank):
    if not memo.result or not memo.page_hashes or not eligible(request):
        return None
    try:
        paths, weak = search.lookup(root, memo.page_hashes, request.query)
    except Exception:  # noqa: BLE001 - optional ONNX and tokenizer exceptions vary by backend
        # Native runtime errors and saturation leave fast recall intact.
        return None
    if not paths:
        return None
    extra = translation.keywords(request.query)
    translated = []
    if extra:
        other = replace(request, query=request.query + " " + extra, include_recent=False)
        result = rank(other, gather(other), [])
        if not result.get("conflicts") and not result.get("degraded"):
            translated = [x["path"] for x in result.get("_ranked_context", [])[:8]]
    if weak:
        if not translated:
            return None
        paths = [p for p in paths if p in translated]
    return Hints(paths, translated, bool(re.search("[а-яА-ЯёЁ]", request.query)), weak)


def vetted(root, hints, hashes):
    """Recheck identities and exclusions on the pinned generation."""
    if not hints:
        return {}
    rows = {}
    for path in hints.paths():
        if path in hashes:
            row = search.record(root, path, hashes[path])
            if row and row[0].get("status", "active") in ("active", "done", ""):
                rows[path] = row[1].strip()[:1200]
    return rows


def merge(rows, hints, original):
    """Weighted reciprocal rank on current eligible results only."""

    def votes(paths, weight):
        return {p: weight / (i + 2) for i, p in enumerate(paths)}

    primary = votes([x["path"] for x in rows if x["path"] in original], 0.35 if hints.translated else 1)
    vector = votes(hints.semantic, 1 if hints.russian else 0.60)
    language = votes(hints.translated, 0.80)
    output = []
    for item in rows:
        p = item["path"]
        active = item.get("temporal_state") == "current" and item.get("status") in ("active", "done", "")
        related = active and (p in vector or p in language)
        if p not in primary and not related:
            continue
        score = primary.get(p, 0)
        if related:
            score += vector.get(p, 0) + language.get(p, 0)
            signals = list(item.get("rank_signals", []))
            if p in vector:
                signals.append("local_multilingual")
            if p in language:
                signals.append("translated_keywords")
            item = dict(item, rank_signals=signals, reason="matched by " + ", ".join(signals))
        output.append(dict(item, score=score))
    return sorted(output, key=lambda x: -x["score"])


def _extra(body, query, hit):
    terms = {t for t in search_terms(query) if len(t) > 2}
    if len(body) <= _PREVIEW or not terms:
        return ""
    primary = hit.get("snippet", "")
    begin = _preview_start(primary, set(search_terms(query)), hit.get("title", ""))
    shown = primary[begin : begin + _PREVIEW].strip()
    title = set(search_terms(hit.get("title", "")))
    best = None
    for offset in range(0, len(body) - 100, 110):
        start = min(offset, len(body) - 380)
        excerpt = body[start : start + 380].strip()
        if not shown or excerpt in shown or shown in excerpt:
            continue
        matches = terms.intersection(re.findall(r"\w+", excerpt.lower()))
        if not matches:
            continue
        outside = len(matches - title)
        if not outside and len(matches) < 2:
            continue
        # Suppress near copies of the existing preview.
        words = set(excerpt.split())
        if len(words.intersection(shown.split())) > 0.72 * len(words):
            continue
        score = (len(matches) + outside, -start)
        if best is None or score > best[0]:
            best = score, excerpt
    return best[1] if best else ""


def supplement(root, result, hashes):
    """Offer a second literal passage for up to three compact recommendations."""
    if result.get("degraded") or result.get("conflicts") or not hashes:
        return
    hits = result.get("recommended_context", [])
    for i, item in enumerate(hits[:3]):
        if (
            item.get("temporal_state") != "current"
            or item.get("verification_state") in {"irrelevant", "historical"}
            or item.get("status") not in {"active", "done", ""}
        ):
            continue
        path = item["path"]
        row = search.record(root, path, hashes.get(path))
        if not row:
            continue
        excerpt = _extra(row[1], result.get("query", ""), item)
        if excerpt:
            hits[i] = dict(item, additional_excerpt=excerpt, content_sha256=hashes[path])
