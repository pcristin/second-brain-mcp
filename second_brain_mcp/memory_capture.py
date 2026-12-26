"""Pure helpers for autonomous memory capture and review routing."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Callable, Iterable


PAGE_TYPES = {
    "goal": "goals",
    "project": "projects",
    "person": "people",
    "source": "sources",
    "idea": "ideas",
    "decision": "decisions",
    "query": "queries",
    "retro": "retros",
    "concept": "concepts",
    "overview": "",
    "log": "",
}
STATUSES = {"active", "paused", "blocked", "done", "draft", "resolved", "archived", "unknown"}
CONFIDENCE_LEVELS = {"high", "medium", "low"}
CAPTURE_OUTCOMES = {
    "recorded_unverified",
    "created",
    "appended",
    "routed_review",
    "rejected_validation",
    "dependency_failure",
    "system_failure",
}
MEMORY_DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "title": {"type": "string"},
        "page_type": {"type": "string", "enum": list(PAGE_TYPES)},
        "status": {"type": "string", "enum": sorted(STATUSES)},
        "confidence": {"type": "string", "enum": sorted(CONFIDENCE_LEVELS)},
        "summary": {"type": "string"},
        "body": {"type": "string"},
        "suggested_links": {
            "type": "array",
            "items": {"type": "string"},
            "maxItems": 10,
        },
        "decision_reason": {"type": "string"},
        "warnings": {
            "type": "array",
            "items": {"type": "string"},
            "maxItems": 10,
        },
    },
    "required": [
        "title",
        "page_type",
        "status",
        "confidence",
        "summary",
        "body",
        "suggested_links",
        "decision_reason",
        "warnings",
    ],
}
from .sensitive_material import SENSITIVE_RE
CLAIM_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9 _/\-]{2,80}?)\s+"
    r"(is|are|uses|use|allows|allow|requires|require|targets|target|"
    r"forbids|forbid|enables|enable|disables|disable|enabled|disabled|supports|support)\s+"
    r"([^.\n]{2,120})",
    re.IGNORECASE,
)
NEGATED_CLAIM_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9 _/\-]{2,80}?)\s+"
    r"(?:does\s+not|do\s+not|doesn't|don't|no\s+longer)\s+"
    r"(use|uses|allow|allows|require|requires|target|targets|enable|enables|support|supports|forbid|forbids)\s+"
    r"([^.\n]{2,120})",
    re.IGNORECASE,
)


def has_bound_claim_subject(subject: str) -> bool:
    """A bare reference cannot identify the same entity across documents."""
    key = normalize_claim_part(subject)
    if re.fullmatch(r"(?:(?:the|this|that|a|an) )?(?:pr|pull request|merge request|issue|ticket)", key):
        return False
    return key not in {
        "", "this", "that", "these", "those", "it", "they", "them", "he", "she",
        "we", "you", "i", "there", "here", "which", "whose", "what", "where", "when",
    }


def claim_scopes_match(left: Any = "global", right: Any = "global") -> bool:
    """Legacy unscoped claims are global; global is never a project wildcard."""
    left, right = str(left or "").strip(), str(right or "").strip()
    if left.casefold() in {"", "unknown"} or right.casefold() in {"", "unknown"}:
        return False
    return left == right


@dataclass(frozen=True)
class CaptureRequest:
    content: str
    intent: str = ""
    page_type: str | None = None
    status: str | None = None
    privacy: str = "personal"
    source_paths: tuple[str, ...] = ()
    source_uris: tuple[str, ...] = ()
    legacy_sources: tuple[str, ...] = ()
    speaker: str = "user"
    speaker_role: str = "owner"
    scope: str = "global"
    observed_at: str = ""
    valid_from: str = ""
    valid_until: str = ""
    trust_zone: str = ""
    retention: str = ""
    lineage_parent: str = ""
    purpose: str = ""
    approved_project_id: str = ""


@dataclass(frozen=True)
class SourceReferences:
    paths: tuple[str, ...]
    uris: tuple[str, ...]
    legacy_used: bool = False

    def legacy_projection(self) -> list[str]:
        return [*self.paths, *self.uris]


class CaptureValidationError(ValueError):
    def __init__(self, field: str, message: str):
        self.field = field
        super().__init__(message)


def normalize_memory_draft(
    draft: dict[str, Any],
    page_type: str | None,
    status: str | None,
    *,
    clean_title: Callable[[str], str],
    clean_content: Callable[[str], str],
    validate_page_type: Callable[[Any], str],
    normalize_status: Callable[[Any], str],
    normalize_confidence: Callable[[Any], str],
) -> dict[str, Any]:
    title = clean_title(str(draft.get("title") or "Captured Memory"))
    selected_type = validate_page_type(
        page_type if page_type is not None else draft.get("page_type") or "query"
    )
    selected_status = normalize_status(
        status if status is not None else draft.get("status") or "active"
    )
    confidence = normalize_confidence(draft.get("confidence", "medium"))
    summary = clean_content(str(draft.get("summary") or draft.get("body") or title))
    body = clean_content(str(draft.get("body") or summary))
    links = [str(link).strip() for link in draft.get("suggested_links", []) if str(link).strip()]
    warnings = [str(warning).strip() for warning in draft.get("warnings", []) if str(warning).strip()]
    decision_reason = str(draft.get("decision_reason") or "OpenAI classified this as durable memory.").strip()
    if SENSITIVE_RE.search(decision_reason) or any(SENSITIVE_RE.search(value) for value in [*links, *warnings]):
        raise ValueError("OpenAI memory draft appears to contain sensitive material")
    return {
        "title": title,
        "page_type": selected_type,
        "status": selected_status,
        "confidence": confidence,
        "summary": summary,
        "body": body,
        "suggested_links": links[:10],
        "decision_reason": decision_reason,
        "warnings": warnings[:10],
    }


def memory_body(draft: dict[str, Any]) -> str:
    parts = [
        draft["summary"],
        "",
        draft["body"],
        "",
        f"Decision reason: {draft['decision_reason']}",
    ]
    if draft["suggested_links"]:
        parts.extend(["", "## Suggested Links", *(f"- {link}" for link in draft["suggested_links"])])
    if draft["warnings"]:
        parts.extend(["", "## Capture Warnings", *(f"- {warning}" for warning in draft["warnings"])])
    return "\n".join(parts).strip()


def capture_routing_reasons(
    draft: dict[str, Any],
    contradiction_candidates: list[dict[str, str]],
) -> list[str]:
    reasons = []
    if draft["confidence"] != "high":
        reasons.append("low_confidence")
    if draft["warnings"]:
        reasons.append("capture_warnings")
    if contradiction_candidates:
        reasons.append("possible_contradiction")
    return reasons


def capture_review_content(
    *,
    body: str,
    page_type: str,
    status: str,
    confidence: str,
    decision_reason: str,
    warnings: list[str],
    routing_reasons: list[str],
    duplicate_candidates: list[dict[str, str]],
    contradiction_candidates: list[dict[str, str]],
    source_list: list[str],
    provenance: dict[str, Any] | None = None,
) -> str:
    lines = [
        "Routing metadata:",
        f"- Routing reasons: {', '.join(routing_reasons)}",
        f"- Confidence: {confidence}",
        f"- Page type: {page_type}",
        f"- Status: {status}",
        f"- Decision reason: {decision_reason}",
    ]
    if provenance:
        lines.append(
            "- Provenance JSON: "
            + json.dumps(provenance, ensure_ascii=False, sort_keys=True)
        )
    if source_list:
        lines.append("- Sources:")
        lines.extend(f"  - {source}" for source in source_list)
    if warnings:
        lines.append("- Capture warnings:")
        lines.extend(f"  - {warning}" for warning in warnings)
    if duplicate_candidates:
        lines.append("- Duplicate candidates:")
        lines.extend(
            f"  - {candidate['path']}: {candidate.get('reason', 'related memory')}"
            for candidate in duplicate_candidates
        )
    if contradiction_candidates:
        lines.append("- Contradiction candidates:")
        lines.extend(
            (
                f"  - {candidate['path']}: draft says `{candidate['draft_claim']}`; "
                f"canonical says `{candidate['canonical_claim']}`"
            )
            for candidate in contradiction_candidates
        )
    lines.extend(["", "Capture draft:", body.rstrip()])
    return "\n".join(lines).strip()


def review_routing_result(
    *,
    review: dict[str, Any],
    title: str,
    page_type: str,
    status: str,
    privacy: str,
    confidence: str,
    decision_reason: str,
    warnings: list[str],
    routing_reasons: list[str],
    duplicate_candidates: list[dict[str, str]],
    contradiction_candidates: list[dict[str, str]],
) -> dict[str, Any]:
    return {
        "action": "review",
        "path": review["path"],
        "review_title": title,
        "page_type": page_type,
        "status": status,
        "privacy": privacy,
        "confidence": confidence,
        "review_required": True,
        "decision_reason": decision_reason,
        "warnings": warnings,
        "routing_reasons": routing_reasons,
        "duplicate_candidates": duplicate_candidates,
        "contradiction_candidates": contradiction_candidates,
        "commit": review["commit"],
    }


def contradiction_candidates_from_pages(
    draft: dict[str, Any],
    pages: Iterable[dict[str, Any]],
    is_active_canonical_page: Callable[[dict[str, Any]], bool],
) -> list[dict[str, str]]:
    draft_claims = extract_simple_claims(f"{draft['title']}. {draft['summary']} {draft['body']}")
    if not draft_claims:
        return []
    candidates = []
    for page in pages:
        if not is_active_canonical_page(page):
            continue
        if not claim_scopes_match(draft.get("scope", "global"), page.get("scope", "global")):
            continue
        for canonical_claim in extract_simple_claims(page["embedding_text"]):
            for draft_claim in draft_claims:
                if draft_claim["key"] != canonical_claim["key"]:
                    continue
                if claim_values_conflict(draft_claim["value"], canonical_claim["value"]):
                    candidates.append(
                        {
                            "path": page["path"],
                            "title": page["title"],
                            "reason": "same subject and relation with different value",
                            "draft_claim": draft_claim["text"],
                            "canonical_claim": canonical_claim["text"],
                        }
                    )
                    break
            if candidates and candidates[-1]["path"] == page["path"]:
                break
        if len(candidates) >= 5:
            break
    return candidates


def extract_simple_claims(text: str) -> list[dict[str, str]]:
    claims = []
    negated_spans = []
    for match in NEGATED_CLAIM_RE.finditer(text):
        negated_spans.append(match.span())
        subject = normalize_claim_part(match.group(1))
        relation = normalize_claim_relation(match.group(2))
        value = normalize_claim_part(match.group(3))
        if len(subject) < 4 or len(value) < 2 or not has_bound_claim_subject(subject):
            continue
        claims.append(
            {
                "key": f"{subject}|{relation}",
                "value": f"not {value}",
                "text": " ".join(match.group(0).split()),
            }
        )
    for match in CLAIM_RE.finditer(text):
        if any(_spans_overlap(match.span(), span) for span in negated_spans):
            continue
        subject = normalize_claim_part(match.group(1))
        relation = normalize_claim_relation(match.group(2))
        value = normalize_claim_part(match.group(3))
        if len(subject) < 4 or len(value) < 2 or not has_bound_claim_subject(subject):
            continue
        claims.append(
            {
                "key": f"{subject}|{relation}",
                "value": value,
                "text": " ".join(match.group(0).split()),
            }
        )
    return claims


def _spans_overlap(left: tuple[int, int], right: tuple[int, int]) -> bool:
    return left[0] < right[1] and right[0] < left[1]


def normalize_claim_relation(value: str) -> str:
    relation = value.lower().strip()
    if relation in {"is", "are"}:
        return "be"
    if relation in {"enabled", "enable", "enables"}:
        return "enable"
    if relation in {"disabled", "disable", "disables"}:
        return "enable"
    if relation in {"forbid", "forbids"}:
        return "allow"
    if relation.endswith("s"):
        relation = relation[:-1]
    return relation


def normalize_claim_part(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", value.lower())).strip()


def claim_values_conflict(draft_value: str, canonical_value: str) -> bool:
    if draft_value == canonical_value:
        return False
    draft_polarity, draft_core = claim_value_polarity(draft_value)
    canonical_polarity, canonical_core = claim_value_polarity(canonical_value)
    if draft_core == canonical_core and draft_polarity != canonical_polarity:
        return True
    if _has_antonym_conflict(draft_value, canonical_value):
        return True
    if draft_value in canonical_value or canonical_value in draft_value:
        return False
    return True


def claim_value_polarity(value: str) -> tuple[str, str]:
    tokens = [token for token in re.split(r"[^a-z0-9]+", value.lower()) if token]
    negative_terms = {"not", "no", "without", "disabled", "disable", "false", "off", "forbidden", "forbid", "forbids", "disallowed", "disallow"}
    positive_terms = {"enabled", "enable", "true", "on", "allowed", "allow", "required", "require"}
    polarity = "negative" if any(token in negative_terms for token in tokens) else "positive"
    if polarity == "positive" and not any(token in positive_terms for token in tokens):
        polarity = "positive"
    core_tokens = [token for token in tokens if token not in negative_terms and token not in positive_terms]
    return polarity, " ".join(core_tokens)


def _has_antonym_conflict(left: str, right: str) -> bool:
    left_terms = set(re.split(r"[^a-z0-9]+", left.lower()))
    right_terms = set(re.split(r"[^a-z0-9]+", right.lower()))
    antonym_pairs = [
        ({"enabled", "enable", "true", "on"}, {"disabled", "disable", "false", "off"}),
        ({"allowed", "allow"}, {"forbidden", "forbid", "forbids", "disallowed", "disallow"}),
    ]
    return any((left_terms & positive and right_terms & negative) or (left_terms & negative and right_terms & positive) for positive, negative in antonym_pairs)


def duplicate_search_query(title: str, body: str) -> str:
    terms = [term for term in re.split(r"[^a-z0-9]+", f"{title} {body}".lower()) if len(term) >= 4]
    return " ".join(terms[:8])


def duplicate_candidates_from_results(
    title: str,
    body: str,
    page_type: str,
    search_results: Iterable[dict[str, Any]],
    page_metadata: Callable[[str], dict[str, Any]],
) -> list[dict[str, str]]:
    if not duplicate_search_query(title, body):
        return []
    results: list[dict[str, str]] = []
    for item in list(search_results)[:5]:
        metadata = page_metadata(item["path"])
        if metadata["page_type"] != page_type:
            continue
        results.append({"path": item["path"], "title": item["title"], "reason": "related lexical match"})
    return results
