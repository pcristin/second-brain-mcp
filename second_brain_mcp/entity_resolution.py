"""Deterministic generalized entity identity and relationship helpers."""

from __future__ import annotations

import hashlib
import re
import unicodedata

from .claim_models import Entity, Relationship


ENTITY_KEY_RE = re.compile(r"[^\w]+", re.UNICODE)


def normalize_entity_key(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(value)).casefold()
    return " ".join(ENTITY_KEY_RE.sub(" ", normalized).split())


def entity_id_for(name: str, kind: str = "entity") -> str:
    key = normalize_entity_key(name)
    return hashlib.sha256(f"{kind}\0{key}".encode("utf-8")).hexdigest()


def resolve_entity(
    name: str,
    *,
    kind: str = "entity",
    protected: bool = False,
    project_id: str = "",
) -> Entity:
    canonical = " ".join(str(name).split()).strip()
    key = normalize_entity_key(canonical)
    return Entity(
        entity_id=hashlib.sha256(f"project\0{project_id}".encode()).hexdigest() if project_id else entity_id_for(canonical, kind),
        canonical_name=canonical,
        kind=kind,
        normalized_key=key,
        protected=protected,
    )


def relationship(
    source: Entity,
    relation: str,
    target: Entity,
    *,
    source_path: str,
    claim_id: str = "",
    confidence: float = 1.0,
    trust_zone: str = "canonical",
) -> Relationship:
    normalized_relation = normalize_entity_key(relation).replace(" ", "_")
    material = (
        f"{source.entity_id}\0{normalized_relation}\0{target.entity_id}\0"
        f"{source_path}\0{claim_id}"
    )
    return Relationship(
        edge_id=hashlib.sha256(material.encode("utf-8")).hexdigest(),
        source_entity_id=source.entity_id,
        relation=normalized_relation or "related_to",
        target_entity_id=target.entity_id,
        source_name=source.canonical_name,
        target_name=target.canonical_name,
        source_path=source_path,
        claim_id=claim_id,
        confidence=max(0.0, min(1.0, float(confidence))),
        trust_zone=trust_zone,
    )
