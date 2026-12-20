"""Immutable structured-memory records derived from canonical Markdown."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone


def effective_claim_status(
    status: str,
    valid_from: str,
    valid_until: str,
    as_of: str,
) -> str:
    """Derive valid-time status without baking the wall clock into the index."""
    if status != "current":
        return status
    try:
        reference = parse_claim_timestamp(as_of)
    except ValueError:
        return status
    if reference is None:
        return status
    try:
        end = parse_claim_timestamp(valid_until)
        if end is not None and reference >= end:
            return "historical"
    except ValueError:
        pass
    try:
        start = parse_claim_timestamp(valid_from)
        if start is not None and reference < start:
            return "future"
    except ValueError:
        pass
    return status


def parse_claim_timestamp(value: str) -> datetime | None:
    """Parse a date or ISO timestamp as a UTC instant for claim comparisons."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.combine(date.fromisoformat(text), time.min)
    except ValueError:
        parsed = datetime.fromisoformat(
            text[:-1] + "+00:00" if text.endswith("Z") else text
        )
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def claim_interval_contains(
    valid_from: str,
    valid_until: str,
    reference: datetime,
) -> bool:
    """Check an exclusive-end claim interval at an already-normalized instant."""
    try:
        start = parse_claim_timestamp(valid_from)
    except ValueError:
        start = None
    try:
        end = parse_claim_timestamp(valid_until)
    except ValueError:
        end = None
    return not (
        (start is not None and reference < start)
        or (end is not None and reference >= end)
    )


@dataclass(frozen=True)
class Claim:
    claim_id: str
    subject: str
    relation: str
    value: str
    confidence: float
    valid_from: str = ""
    valid_until: str = ""
    observed_at: str = ""
    scope: str = "global"
    status: str = "current"
    source_path: str = ""
    extraction_activity: str = "deterministic:unknown"
    extraction_model: str = ""


@dataclass(frozen=True)
class Provenance:
    claim_id: str
    source_path: str
    source_uri_hash: str = ""
    speaker: str = "unknown"
    speaker_role: str = "unknown"
    content_hash: str = ""
    lineage_parent: str = ""
    extraction_activity: str = "deterministic:unknown"
    extraction_model: str = ""
    observed_at: str = ""


@dataclass(frozen=True)
class Entity:
    entity_id: str
    canonical_name: str
    kind: str
    normalized_key: str
    protected: bool = False


@dataclass(frozen=True)
class Relationship:
    edge_id: str
    source_entity_id: str
    relation: str
    target_entity_id: str
    source_name: str
    target_name: str
    source_path: str
    claim_id: str = ""
    confidence: float = 1.0
    trust_zone: str = "canonical"


@dataclass(frozen=True)
class PageIntelligence:
    path: str
    title: str
    trust_zone: str
    retention: str
    content_hash: str
    claims: tuple[Claim, ...] = field(default_factory=tuple)
    provenance: dict[str, Provenance] = field(default_factory=dict)
    entities: tuple[Entity, ...] = field(default_factory=tuple)
    aliases: tuple[tuple[str, str, float], ...] = field(default_factory=tuple)
    relationships: tuple[Relationship, ...] = field(default_factory=tuple)
