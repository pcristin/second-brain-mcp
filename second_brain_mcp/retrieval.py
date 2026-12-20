"""Pure retrieval helper functions for ranking, vectors, and chunk identity."""

from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import math
import re
import struct
from datetime import date, datetime, time, timezone
from typing import Any

from .memory_taxonomy import taxonomy_metadata, taxonomy_search_text


RETRIEVAL_CHUNK_ID_VERSION = "5"

SEARCH_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "did",
    "do",
    "does",
    "for",
    "from",
    "how",
    "in",
    "is",
    "it",
    "now",
    "of",
    "on",
    "or",
    "the",
    "to",
    "was",
    "were",
    "what",
    "when",
    "where",
    "which",
    "who",
    "why",
    "with",
}
META_CONTEXT_TERMS = {
    "audit",
    "fix",
    "fixed",
    "freshness",
    "hardening",
    "implementation",
    "index",
    "ranking",
    "regression",
    "reindex",
    "retrieval",
    "review",
    "schema",
    "upgrade",
}
META_PAGE_TERMS = META_CONTEXT_TERMS | {
    "deterministic entity signals",
    "embedding hash",
    "retrieval index",
    "tool audit",
    "vector index",
}
HISTORICAL_CONTEXT_TERMS = {
    "deprecated",
    "expired",
    "formerly",
    "originally",
    "historical",
    "history",
    "legacy",
    "old",
    "past",
    "previous",
    "previously",
    "prior",
    "superseded",
    "was",
    "were",
    "раньше",
    "ранее",
    "прежде",
    "история",
    "изначально",
    "прежний",
    "прежняя",
    "прежнее",
    "прежние",
    "был",
    "была",
    "было",
    "были",
}
STATUS_CONTEXT_TERMS = {
    "active": {"active", "current", "live", "ongoing"},
    "blocked": {"block", "blocked", "blocking", "stuck"},
    "paused": {"pause", "paused", "parked"},
    "draft": {"draft", "drafted", "unreviewed"},
    "resolved": {"resolved", "parked"},
    "archived": {"archived", "archive"},
    "done": {"complete", "completed", "done", "finished"},
    "unknown": {"unknown"},
}
NON_CURRENT_STATUSES = {"archived", "blocked", "draft", "paused"}


def embedding_to_blob(embedding: list[float]) -> bytes:
    if not embedding:
        return b""
    return struct.pack(f"<{len(embedding)}f", *(float(value) for value in embedding))


def embedding_from_blob(blob: bytes, dimensions: int) -> list[float]:
    if dimensions < 1:
        return []
    expected_bytes = dimensions * 4
    if len(blob) != expected_bytes:
        raise ValueError(f"embedding blob has {len(blob)} bytes, expected {expected_bytes}")
    return list(struct.unpack(f"<{dimensions}f", blob))


def clean_retrieval_chunk_text(text: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", text.strip())


def embedding_input_text(title: str, heading: str, text: str, metadata: dict[str, Any]) -> str:
    """One representation shared by index hashes and actual provider requests."""
    value = f"{title}\n{heading}\n{text}"
    taxonomy_text = taxonomy_search_text(metadata)
    return value + f"\nSubjects: {taxonomy_text}" if taxonomy_text else value


def build_retrieval_chunk(
    page: dict[str, Any],
    ordinal: int,
    heading: str,
    text: str,
    identity_ordinal: int = 0,
) -> dict[str, Any]:
    clean_text = clean_retrieval_chunk_text(text)
    chunk_identity = json.dumps(
        [page["path"], heading, clean_text, identity_ordinal],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    chunk_id = hashlib.sha256(chunk_identity.encode("utf-8")).hexdigest()
    embedding_text = embedding_input_text(page['title'], heading, clean_text, page)
    return {
        "chunk_id": chunk_id,
        "path": page["path"],
        "title": page["title"],
        "page_type": page.get("page_type", ""),
        "status": page.get("status", ""),
        "privacy": page.get("privacy", ""),
        "scope": page.get("scope", "global"),
        "trust_zone": page.get("trust_zone", "canonical"),
        **taxonomy_metadata(page),
        "valid_from": page.get("valid_from", ""),
        "valid_until": page.get("valid_until", ""),
        "supersedes": page.get("supersedes", ""),
        "superseded_by": page.get("superseded_by", ""),
        "ordinal": ordinal,
        "heading": heading,
        "text": clean_text,
        "content_hash": hashlib.sha256(clean_text.encode("utf-8")).hexdigest(),
        "embedding_hash": hashlib.sha256(embedding_text.encode("utf-8")).hexdigest(),
        "embedding_text": embedding_text,
        "snippet": clean_text[:500],
    }


def embedding_cache_key(path: str, content_hash: str, model: str, dimensions: int) -> str:
    return hashlib.sha256(f"{path}|{content_hash}|{model}|{dimensions}".encode("utf-8")).hexdigest()


def vector_norm(values: list[float]) -> float:
    return math.sqrt(math.sumprod(values, values))


def cosine_similarity(
    left: list[float],
    right: list[float],
    *,
    left_norm: float | None = None,
) -> float:
    if not left or not right:
        return 0.0
    size = min(len(left), len(right))
    left_values = left if size == len(left) else left[:size]
    right_values = right if size == len(right) else right[:size]
    dot = math.sumprod(left_values, right_values)
    if left_norm is None or size != len(left):
        left_norm = vector_norm(left_values)
    right_norm = vector_norm(right_values)
    if not left_norm or not right_norm:
        return 0.0
    return dot / (left_norm * right_norm)


def reciprocal_rank_fusion(
    ranked_sources: list[tuple[str, list[dict[str, Any]], float]],
    key: str = "path",
    rank_constant: int = 60,
) -> dict[str, dict[str, Any]]:
    fused: dict[str, dict[str, Any]] = {}
    for signal, items, weight in ranked_sources:
        seen: set[str] = set()
        for rank, item in enumerate(items, start=1):
            item_key = str(item.get(key, ""))
            if not item_key or item_key in seen:
                continue
            seen.add(item_key)
            existing = fused.setdefault(item_key, {"score": 0.0, "rank_signals": [], "ranks": {}})
            existing["score"] += float(weight) / (rank_constant + rank)
            existing["ranks"][signal] = rank
            if signal not in existing["rank_signals"]:
                existing["rank_signals"].append(signal)
    return fused


def search_terms(query: str) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    # Unicode word characters preserve Cyrillic while retaining ASCII/underscore behavior.
    # Keep lower(), matching indexed evidence and existing relevance comparisons.
    for term in re.findall(r"\w+", str(query or "").lower()):
        if len(term) < 2 or term in SEARCH_STOPWORDS:
            continue
        if term in seen:
            continue
        seen.add(term)
        terms.append(term)
    return terms


def query_requests_meta_context(query: str) -> bool:
    terms = set(search_terms(query))
    return bool(terms & META_CONTEXT_TERMS)


def is_meta_context_page(metadata: dict[str, Any]) -> bool:
    title = str(metadata.get("title", "")).lower()
    path = str(metadata.get("path", "")).lower()
    haystack = f"{title} {path}"
    if metadata.get("page_type") == "log" and "review" in haystack:
        return True
    return bool(re.search(r"\b(?:bug)?fix(?:ed|es|ing)?\b", haystack)) or any(
        term in haystack for term in META_PAGE_TERMS - {"fix", "fixed"}
    )


def fts_query(query: str) -> str:
    # A standalone abbreviated Git revision may occur only as a full SHA.
    # Keep all ordinary questions and numeric/date lookups exact.
    token = str(query or "").strip().lower()
    if re.fullmatch(r"(?=.*\d)(?=.*[a-f])[0-9a-f]{7,39}", token):
        return token + "*"
    return " OR ".join(search_terms(query))


def combined_ranked_results(
    items: list[dict[str, Any]],
    fusion: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    combined: dict[str, dict[str, Any]] = {}
    for item in items:
        rel_path = item["path"]
        fused = fusion.get(rel_path, {"score": 0.0, "rank_signals": []})
        existing = combined.get(rel_path, {"path": rel_path, "title": item["title"]})
        if item.get("snippets") and not existing.get("snippets"):
            existing["snippets"] = item["snippets"]
        if item.get("snippet") and not existing.get("snippet"):
            existing["snippet"] = item["snippet"]
        existing["lexical_score"] = max(float(existing.get("lexical_score", 0.0)), float(item.get("score", 0.0)))
        existing.setdefault("semantic_score", 0.0)
        existing["score"] = fused["score"]
        existing["rank_signals"] = fused["rank_signals"]
        combined[rel_path] = existing
    return combined


def chunk_fts_text(chunk: dict[str, Any]) -> str:
    lifecycle_lines = []
    taxonomy_text = taxonomy_search_text(chunk)
    if taxonomy_text:
        lifecycle_lines.append(taxonomy_text)
    for field in ("valid_from", "valid_until", "supersedes", "superseded_by"):
        value = str(chunk.get(field, "") or "").strip()
        if value:
            lifecycle_lines.append(f"{field} {value}")
    if chunk.get("valid_until") or chunk.get("superseded_by"):
        lifecycle_lines.append("expired historical superseded previous")
    if chunk.get("valid_from"):
        lifecycle_lines.append("current valid")
    return "\n".join([str(chunk.get("text", "")), *lifecycle_lines]).strip()


def apply_lifecycle_rank(
    score: float,
    signals: list[str],
    metadata: dict[str, Any],
    query_text: str,
) -> tuple[float, list[str]]:
    if not has_lifecycle_metadata(metadata):
        return score, signals
    adjusted_signals = list(signals)
    state = lifecycle_state(metadata)
    if query_requests_historical_context(query_text):
        if state["historical"]:
            score *= 1.8
            if "historical" not in adjusted_signals:
                adjusted_signals.append("historical")
        elif state["current"]:
            score *= 0.85
    else:
        if state["current"]:
            score *= 1.25
            if "lifecycle" not in adjusted_signals:
                adjusted_signals.append("lifecycle")
        elif state["not_started"]:
            score *= 0.55
            if "lifecycle" not in adjusted_signals:
                adjusted_signals.append("lifecycle")
        elif state["historical"]:
            score *= 0.55
            if "historical" not in adjusted_signals:
                adjusted_signals.append("historical")
    return score, adjusted_signals


def query_requests_status_context(query_text: str) -> str | None:
    if len(query_text) <= 1000:
        return _cached_status_context(query_text)
    return _status_context(query_text)


@lru_cache(maxsize=128)
def _cached_status_context(query_text: str) -> str | None:
    return _status_context(query_text)


def _status_context(query_text: str) -> str | None:
    terms = {term for term in re.split(r"[^a-z0-9]+", query_text.lower()) if term}
    for status, status_terms in STATUS_CONTEXT_TERMS.items():
        if terms & status_terms:
            return status
    return None


def apply_status_rank(
    score: float,
    signals: list[str],
    metadata: dict[str, Any],
    query_text: str,
) -> tuple[float, list[str]]:
    status = str(metadata.get("status", "") or "").strip().lower()
    if not status:
        return score, signals
    requested_status = query_requests_status_context(query_text)
    adjusted_signals = list(signals)
    if requested_status == status:
        score *= 1.35
    elif status in NON_CURRENT_STATUSES and requested_status in {None, "active"}:
        score *= 0.45
    else:
        return score, signals
    if "status" not in adjusted_signals:
        adjusted_signals.append("status")
    return score, adjusted_signals


@lru_cache(maxsize=4096)
def _coverage_terms(candidate_text: str) -> frozenset[str]:
    return frozenset(search_terms(candidate_text))


# Longer chunks otherwise get tokenized once per query, even though their text
# is part of the same validated corpus. A separate cap keeps the cache bounded.
@lru_cache(maxsize=256)
def _long_coverage_terms(candidate_text: str) -> frozenset[str]:
    return frozenset(search_terms(candidate_text))


def apply_term_coverage_rank(
    score: float,
    signals: list[str],
    query_terms: list[str],
    candidate_text: str,
) -> tuple[float, list[str]]:
    if len(query_terms) < 4:
        return score, signals
    # Chunk text is shared across queries. Keep only bounded, exact-text entries.
    if len(candidate_text) <= 4096:
        candidate_terms = _coverage_terms(candidate_text)
    elif len(candidate_text) <= 16384:
        candidate_terms = _long_coverage_terms(candidate_text)
    else:
        candidate_terms = frozenset(search_terms(candidate_text))
    if not candidate_terms:
        return score, signals
    matched = sum(1 for term in query_terms if term in candidate_terms)
    coverage = matched / max(1, len(query_terms))
    multiplier = 0.85 + (0.45 * coverage)
    adjusted_score = score * multiplier
    if multiplier <= 1.05:
        return adjusted_score, signals
    adjusted_signals = list(signals)
    if "term_coverage" not in adjusted_signals:
        adjusted_signals.append("term_coverage")
    return adjusted_score, adjusted_signals


def has_lifecycle_metadata(metadata: dict[str, Any]) -> bool:
    return any(metadata.get(field) for field in ("valid_from", "valid_until", "supersedes", "superseded_by"))


def query_requests_historical_context(query_text: str) -> bool:
    terms = set(re.findall(r"[^\W_]+", query_text.casefold()))
    if terms & HISTORICAL_CONTEXT_TERMS:
        return True
    # "Before noon" and "до завтра" express a deadline, not a prior version.
    return bool(re.search(
        r"\b(?:used to|до (?:смены|перехода|обновления|изменения|замены|переезда)|"
        r"before (?:we (?:switched|changed|moved)|the (?:move|switch|change|update)))\b"
        r"|\bdid\b.{0,120}\b(?:use to\b|before\s*[?!.]*$)",
        query_text.casefold(),
    ))


def lifecycle_state(metadata: dict[str, Any]) -> dict[str, bool]:
    now = datetime.now(timezone.utc)
    valid_from = parse_lifecycle_timestamp(metadata.get("valid_from", ""))
    valid_until = parse_lifecycle_timestamp(metadata.get("valid_until", ""))
    not_started = bool(valid_from and valid_from > now)
    expired = bool(valid_until and now >= valid_until)
    historical = expired
    return {
        "current": not not_started and not historical,
        "historical": historical,
        "not_started": not_started,
    }


def parse_lifecycle_timestamp(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.combine(date.fromisoformat(text), time.min)
    except ValueError:
        try:
            parsed = datetime.fromisoformat(
                text[:-1] + "+00:00" if text.endswith("Z") else text
            )
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_lifecycle_date(value: str) -> Any | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text[:10]).date()
    except ValueError:
        return None
