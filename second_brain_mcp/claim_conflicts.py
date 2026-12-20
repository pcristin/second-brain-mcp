"""Scoped contradiction matching over currently valid trusted claim rows."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .claim_models import claim_interval_contains, parse_claim_timestamp
from .memory_capture import (
    claim_scopes_match, claim_values_conflict, has_bound_claim_subject,
    normalize_claim_part, normalize_claim_relation,
)


def indexed_contradiction_candidates(
    path: Path, draft_claims: list[dict[str, str]], *, current_date: str, limit: int,
) -> list[dict[str, str]]:
    reference = parse_claim_timestamp(current_date)
    candidates: list[dict[str, str]] = []
    with sqlite3.connect(path) as conn:
        rows = conn.execute(
            "SELECT c.subject,c.relation,c.value,c.valid_from,c.valid_until,"
            "c.source_path,p.title,c.scope FROM memory_claims c JOIN memory_pages p "
            "ON p.source_path=c.source_path "
            "WHERE c.status='current' AND p.trust_zone IN "
            "('protected','canonical','reviewed') "
            "ORDER BY c.confidence DESC,c.observed_at DESC"
        )
    for subject, relation, value, valid_from, valid_until, path, title, scope in rows:
        if not has_bound_claim_subject(str(subject)):
            continue
        if not claim_interval_contains(valid_from, valid_until, reference):
            continue
        canonical_key = (
            f"{normalize_claim_part(str(subject))}|"
            f"{normalize_claim_relation(str(relation).replace('_', ' '))}"
        )
        canonical_value = normalize_claim_part(str(value))
        for draft in draft_claims:
            if not claim_scopes_match(draft.get("scope", "global"), scope):
                continue
            if draft.get("key") != canonical_key:
                continue
            if not claim_values_conflict(
                str(draft.get("value", "")),
                canonical_value,
            ):
                continue
            candidates.append(
                {
                    "path": str(path),
                    "title": str(title),
                    "reason": (
                        "currently valid claim has the same subject and "
                        "relation with a conflicting value"
                    ),
                    "draft_claim": str(draft.get("text", "")),
                    "canonical_claim": f"{subject} {relation} {value}",
                }
            )
            break
        if len(candidates) >= max(1, min(int(limit), 20)):
            break
    return candidates
