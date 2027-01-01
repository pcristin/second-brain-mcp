"""Conservative claim/provenance/relationship extraction from Markdown."""

from __future__ import annotations

from bisect import bisect_right
import hashlib
from itertools import accumulate
import json
import re
from typing import Any

from .claim_models import Claim, PageIntelligence, Provenance
from .entity_resolution import (
    normalize_entity_key,
    relationship,
    resolve_entity,
)
from .frontmatter import parse_frontmatter, strip_frontmatter
from .trust_policy import retention_for_memory, trust_zone_for_path


STRUCTURED_CLAIMS_RE = re.compile(
    r"^## Structured Claims\s*```json\s*(\[.*?\])\s*```",
    re.MULTILINE | re.DOTALL,
)
WIKILINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]")
_RELATIONS = "prefers|avoids|uses|owns|works on|depends on|is|has"
_SUBJECT_TAIL = 80
_VALUE_LIMIT = 180
SIMPLE_CLAIM_RE = re.compile(
    rf"\b(?P<subject>the user|user|[A-Z][A-Za-z0-9 _.-]{{1,{_SUBJECT_TAIL}}})\s+"
    rf"(?P<relation>{_RELATIONS})\s+(?P<value>[^.\n]{{2,{_VALUE_LIMIT}}})[.]",
    re.IGNORECASE,
)
_RELATION_WINDOW = re.compile(rf"(?<!\s)\s+(?:{_RELATIONS})(?=(\s+))", re.IGNORECASE)


def simple_claim_matches(body):
    """Run the original regex only in spans that could contain a full match."""
    if len(body) < 2048:
        yield from SIMPLE_CLAIM_RE.finditer(body)
        return
    start = end = 0
    for relation in _RELATION_WINDOW.finditer(body):
        # Count subject and value bounds outside the *entire* whitespace runs.
        # The right run is a lookahead so adjacent verbs retain their left run.
        left = max(0, relation.start() - 1 - _SUBJECT_TAIL)
        right = min(len(body), relation.end(1) + _VALUE_LIMIT + 1)
        if left > end:
            if end:
                yield from SIMPLE_CLAIM_RE.finditer(body, start, end)
            start = left
        end = max(end, right)
    if end:
        yield from SIMPLE_CLAIM_RE.finditer(body, start, end)


RELATION_MAP = {
    "works on": "works_on",
    "depends on": "depends_on",
    "is": "is_a",
}
PROTECTED_TYPES = {"goal", "person"}


def extract_page_intelligence(path: str, text: str, *, body: str | None = None) -> PageIntelligence:
    metadata = parse_frontmatter(text) or {}
    title = _title(metadata, text, path)
    trust_zone = _trust_zone(path, metadata)
    retention = retention_for_memory(metadata)
    content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    page_entity = resolve_entity(
        title,
        kind=metadata.get("type") or "page",
        protected=trust_zone == "protected",
        project_id=metadata.get("project_id", "") if metadata.get("entity_kind") == "project_definition" else "",
    )
    entities = {page_entity.entity_id: page_entity}
    aliases: list[tuple[str, str, float]] = [
        (normalize_entity_key(title), page_entity.entity_id, 1.0)
    ]
    if body is None:
        body = _claim_body(text)
    claims = extract_page_claims(path, text, metadata=metadata, body=body)
    provenance = {claim.claim_id: _provenance(claim, metadata, content_hash) for claim in claims}
    relationships = []

    for target_name in dict.fromkeys(WIKILINK_RE.findall(body)):
        target = resolve_entity(target_name, kind="page")
        entities[target.entity_id] = target
        aliases.append((normalize_entity_key(target_name), target.entity_id, 1.0))
        relationships.append(
            relationship(
                page_entity,
                "references",
                target,
                source_path=path,
                trust_zone=trust_zone,
            )
        )

    for claim in claims:
        subject = resolve_entity(
            claim.subject,
            kind="person" if claim.subject.casefold() in {"user", "the user"} else "entity",
            protected=claim.subject.casefold() in {"user", "the user"},
        )
        target = resolve_entity(claim.value, kind="value")
        entities[subject.entity_id] = subject
        entities[target.entity_id] = target
        aliases.extend(
            (
                (normalize_entity_key(subject.canonical_name), subject.entity_id, 0.9),
                (normalize_entity_key(target.canonical_name), target.entity_id, 0.8),
            )
        )
        relationships.append(
            relationship(
                subject,
                claim.relation,
                target,
                source_path=path,
                claim_id=claim.claim_id,
                confidence=claim.confidence,
                trust_zone=trust_zone,
            )
        )

    return PageIntelligence(
        path=path,
        title=title,
        trust_zone=trust_zone,
        retention=retention,
        content_hash=content_hash,
        claims=claims,
        provenance=provenance,
        entities=tuple(entities.values()),
        aliases=tuple(dict.fromkeys(aliases)),
        relationships=tuple(relationships),
    )


def _claim_body(text: str) -> str:
    return STRUCTURED_CLAIMS_RE.sub("", strip_frontmatter(text))


def extract_page_claims(path: str, text: str, *, metadata=None, body=None,
                        structured_records=None) -> tuple[Claim, ...]:
    """Extract the same ordered claims for graph indexing and temporal ranking."""
    if metadata is None:
        metadata = parse_frontmatter(text) or {}
    if body is None:
        body = _claim_body(text)
    claims: list[Claim] = []
    seen = set()
    defaults = _claim_defaults(metadata, text)

    for raw, span in _structured_claims(text, with_spans=structured_records is not None):
        claim = _claim_from_values(
            path,
            raw,
            defaults,
            "deterministic:structured_block",
        )
        if claim is not None:
            if structured_records is not None:
                # Ordinal identity also distinguishes claims with the same
                # normalized ID in different scopes or with different spelling.
                structured_records[len(claims)] = (span, str(raw.get("status", "current")).casefold())
            claims.append(claim)
            seen.add(claim.claim_id)

    for match in simple_claim_matches(body):
        values = {
            "subject": match.group("subject"),
            "relation": match.group("relation"),
            "value": match.group("value"),
            "confidence": _confidence(metadata.get("confidence"), 0.75),
        }
        claim = _claim_from_values(
            path,
            values,
            defaults,
            "deterministic:sentence",
        )
        if claim is None or claim.claim_id in seen:
            continue
        claims.append(claim)
        seen.add(claim.claim_id)

    return tuple(claims)


def _structured_claims(text: str, *, with_spans: bool):
    """Validate the whole array before locating individual original objects."""
    match = STRUCTURED_CLAIMS_RE.search(text)
    if match is None:
        return
    try:
        entries = json.loads(match.group(1))
    except json.JSONDecodeError:
        return
    if not with_spans:
        for item in entries:
            if isinstance(item, dict):
                yield item, None
        return
    starts = list(accumulate(map(len, text.splitlines(keepends=True)), initial=0))
    decoder = json.JSONDecoder()
    cursor = match.start(1) + 1
    for item in entries:
        while text[cursor] in " \t\r\n,":
            cursor += 1
        _, end = decoder.raw_decode(text, cursor)
        if isinstance(item, dict):
            yield item, (bisect_right(starts, cursor), bisect_right(starts, end - 1), text[cursor:end])
        cursor = end


def _claim_defaults(metadata: dict[str, str], text: str = "") -> dict[str, str]:
    return {
        "valid_from": metadata.get("valid_from") or metadata.get("created", ""),
        "valid_until": metadata.get("valid_until", ""),
        "observed_at": metadata.get("observed_at") or metadata.get("updated", ""),
        "scope": metadata.get("scope") or "global",
        "status": _claim_status(metadata, text),
    }


def _claim_status(metadata: dict[str, str], text: str = "") -> str:
    if metadata.get("retracted_at"):
        return "retracted"
    from .temporal_selection import frontmatter_path_list, normalize_path_list
    raw = metadata.get("superseded_by")
    successors = (normalize_path_list(raw) if raw else
                  frontmatter_path_list(text.replace("\r\n", "\n"), "superseded_by"))
    if successors:
        return "superseded"
    return "current"


def _claim_from_values(
    path: str,
    values: dict[str, Any],
    defaults: dict[str, str],
    activity: str,
) -> Claim | None:
    subject = " ".join(str(values.get("subject", "")).split()).strip()
    if subject.casefold() == "the user":
        subject = "user"
    relation = normalize_entity_key(str(values.get("relation", ""))).replace(" ", "_")
    relation = RELATION_MAP.get(relation.replace("_", " "), relation)
    value = " ".join(str(values.get("value", "")).split()).strip()
    if not subject or not relation or not value:
        return None
    valid_from = str(values.get("valid_from") or defaults["valid_from"])
    valid_until = str(values.get("valid_until") or defaults["valid_until"])
    observed_at = str(values.get("observed_at") or defaults["observed_at"])
    scope = str(values.get("scope") or defaults["scope"])
    material = (
        f"{path}\0{normalize_entity_key(subject)}\0{relation}\0"
        f"{normalize_entity_key(value)}\0{valid_from}\0{valid_until}"
    )
    return Claim(
        claim_id=hashlib.sha256(material.encode("utf-8")).hexdigest(),
        subject=subject,
        relation=relation,
        value=value,
        confidence=_confidence(values.get("confidence"), 0.75),
        valid_from=valid_from,
        valid_until=valid_until,
        observed_at=observed_at,
        scope=scope,
        status=defaults["status"],
        source_path=path,
        extraction_activity=activity,
        extraction_model=str(values.get("extraction_model") or ""),
    )


def _provenance(
    claim: Claim,
    metadata: dict[str, str],
    content_hash: str,
) -> Provenance:
    source_uri = metadata.get("source_uri", "")
    return Provenance(
        claim_id=claim.claim_id,
        source_path=claim.source_path,
        source_uri_hash=(
            hashlib.sha256(source_uri.encode("utf-8")).hexdigest()
            if source_uri
            else ""
        ),
        speaker=metadata.get("speaker") or (
            "external_source"
            if claim.source_path.startswith("raw/")
            else "user"
        ),
        speaker_role=metadata.get("speaker_role") or (
            "source"
            if claim.source_path.startswith("raw/")
            else "owner"
        ),
        content_hash=content_hash,
        lineage_parent=metadata.get("consolidated_into", ""),
        extraction_activity=claim.extraction_activity,
        extraction_model=claim.extraction_model,
        observed_at=claim.observed_at,
    )


def _title(metadata: dict[str, str], text: str, path: str) -> str:
    if metadata.get("title"):
        return metadata["title"]
    for line in strip_frontmatter(text).splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return path.rsplit("/", 1)[-1].removesuffix(".md").replace("-", " ").title()


def _trust_zone(path: str, metadata: dict[str, str]) -> str:
    return trust_zone_for_path(path, metadata).value


def _confidence(value: Any, default: float) -> float:
    names = {"high": 0.9, "medium": 0.7, "low": 0.4}
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return max(0.0, min(1.0, float(value)))
    return names.get(str(value).casefold(), default)
