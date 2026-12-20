"""Trust-zone and protected-memory rules for retrieval and mutation."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Mapping


class TrustZone(StrEnum):
    PROTECTED = "protected"
    CANONICAL = "canonical"
    REVIEWED = "reviewed"
    EXTERNAL = "external"
    UNTRUSTED = "untrusted"


DEFAULT_RECALL_ZONES = {
    TrustZone.PROTECTED,
    TrustZone.CANONICAL,
    TrustZone.REVIEWED,
}
PROTECTED_TYPES = {"goal", "person"}


def trust_zone_for_path(
    path: str,
    metadata: Mapping[str, str],
) -> TrustZone:
    normalized = str(path).replace("\\", "/")
    explicit = str(metadata.get("trust_zone", "")).casefold()
    if normalized.startswith("raw/"):
        return TrustZone.UNTRUSTED
    if normalized.startswith("wiki/sources/"):
        if explicit == TrustZone.REVIEWED.value:
            return TrustZone.REVIEWED
        return TrustZone.EXTERNAL
    if normalized.startswith("reviews/"):
        return TrustZone.REVIEWED
    if explicit in {zone.value for zone in TrustZone}:
        return TrustZone(explicit)
    if str(metadata.get("type", "")).casefold() in PROTECTED_TYPES:
        return TrustZone.PROTECTED
    if str(metadata.get("source_uri", "") or metadata.get("source_ref", "")):
        return TrustZone.EXTERNAL
    return TrustZone.CANONICAL


def can_influence_default_recall(zone: TrustZone | str) -> bool:
    try:
        normalized = TrustZone(str(zone))
    except ValueError:
        return False
    return normalized in DEFAULT_RECALL_ZONES


def is_protected_memory(
    path: str,
    metadata: Mapping[str, str],
) -> bool:
    return trust_zone_for_path(path, metadata) == TrustZone.PROTECTED


def validate_trust_override(
    *,
    requested: str,
    source_zone: TrustZone | str,
    caller_authoritative: bool,
) -> TrustZone:
    try:
        requested_zone = TrustZone(str(requested).casefold())
        original_zone = TrustZone(str(source_zone))
    except ValueError as exc:
        raise ValueError("invalid trust zone") from exc
    if (
        requested_zone in {TrustZone.PROTECTED, TrustZone.CANONICAL}
        and original_zone in {TrustZone.EXTERNAL, TrustZone.UNTRUSTED}
        and not caller_authoritative
    ):
        raise ValueError("model or source content cannot upgrade trust")
    if requested_zone == TrustZone.PROTECTED and not caller_authoritative:
        raise ValueError("protected trust requires authoritative caller")
    return requested_zone


def retention_for_memory(metadata: Mapping[str, str]) -> str:
    value = str(metadata.get("retention", "")).casefold()
    if value in {"permanent", "standard", "ephemeral"} or re.fullmatch(
        r"\d+d",
        value,
    ):
        return value
    return (
        "permanent"
        if str(metadata.get("type", "")).casefold() in PROTECTED_TYPES
        else "standard"
    )
