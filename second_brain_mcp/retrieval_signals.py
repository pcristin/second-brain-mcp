"""Pure entity extraction and signal filtering shared by index and retrieval."""
import hashlib
from typing import Any

ENTITY_PATTERNS = (
    ("platform", "telegram", ("telegram",)),
    ("product", "openclaw", ("openclaw",)),
    ("project", "second brain", ("second brain", "second-brain")),
    ("protocol", "ssh stdio", ("ssh stdio", "stdio mcp", "ssh-stdio")),
    (
        "concept",
        "embedding cache",
        ("embedding cache", "cache path", "embeddings stored", "embeddings.sqlite3", "retrieval.sqlite3"),
    ),
    ("concept", "telegram writes", ("telegram writes", "telegram write")),
    (
        "concept",
        "confirmation policy",
        ("confirmation", "without confirmation", "no confirmation", "extra confirmation"),
    ),
    (
        "concept",
        "safety controls",
        ("safety", "safe", "protected", "protection", "allowlist", "validation", "audit", "auditable"),
    ),
)


def entity_id(kind: str, canonical_name: str) -> str:
    return hashlib.sha256(f"{kind}|{canonical_name}".encode("utf-8")).hexdigest()


def extract_entities(text: str) -> list[dict[str, str]]:
    lowered = str(text or "").lower()
    matched: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for kind, canonical_name, aliases in ENTITY_PATTERNS:
        if not any(alias in lowered for alias in aliases):
            continue
        key = (kind, canonical_name)
        if key in seen:
            continue
        seen.add(key)
        matched.append({"kind": kind, "canonical_name": canonical_name})
    return matched


def strong_entity_results(entity_results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not entity_results:
        return []
    max_score = max(int(item.get("entity_score", 0)) for item in entity_results)
    if max_score <= 1:
        return entity_results
    return [item for item in entity_results if int(item.get("entity_score", 0)) == max_score]
