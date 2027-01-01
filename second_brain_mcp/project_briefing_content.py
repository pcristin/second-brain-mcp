"""Citation-grounded briefing section construction."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .claim_extraction import STRUCTURED_CLAIMS_RE
from .temporal_selection import claim_literal, current_claim, parse_temporal_timestamp

_CHECKBOX = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+\[\s\]\s+\S")
_ANY_CHECKBOX = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+\[[ xX]\]")
_LINK = r"\[\[[^\[\]]+\]\]"
_NAVIGATION = re.compile(
    rf"(?:Related:\s*)?{_LINK}(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+|\s*){_LINK})*\.?", re.I,
)
_OPEN_STATUS = {"open", "pending", "unresolved", "in_progress", "active", "blocked"}
_CLOSED_STATUS = {"cancelled", "canceled", "completed", "complete", "done", "closed", "resolved", "retracted", "withdrawn", "archived", "deleted", "superseded"}

def _frontmatter_lines(text: str) -> tuple[list[str], int]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        return lines, 0
    for index in range(1, len(lines)):
        if lines[index].rstrip("\r\n") == "---":
            return lines, index + 1
    return lines, 0


def _normal_text(value: str) -> str:
    return " ".join(str(value).casefold().split())


def citation_for_lines(
    source: dict[str, Any],
    line_start: int,
    line_end: int,
) -> dict[str, Any] | None:
    lines = str(source["text"]).splitlines(keepends=True)
    if line_start < 1 or line_end < line_start or line_end > len(lines):
        return None
    excerpt = "".join(lines[line_start - 1 : line_end])
    digest = hashlib.sha256(bytes(source["raw"])).hexdigest()
    identifier = hashlib.sha256(
        f"{source['path']}\0{digest}\0{line_start}\0{line_end}".encode("utf-8")
    ).hexdigest()
    return {
        "id": identifier,
        "path": str(source["path"]),
        "content_sha256": digest,
        "line_start": line_start,
        "line_end": line_end,
        "excerpt": excerpt,
    }


def evidence_item(
    source: dict[str, Any],
    line_start: int,
    line_end: int,
    *,
    text: str | None = None,
    effective_at: str = "",
    kind: str,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    citation = citation_for_lines(source, line_start, line_end)
    if citation is None:
        return None
    selected_text = text if text is not None else citation["excerpt"]
    item = {
        "text": str(selected_text).rstrip("\r\n"),
        "citation_ids": [citation["id"]],
        "effective_at": str(effective_at or ""),
        "kind": kind,
    }
    return item, citation


def _claim_line_range(source: dict[str, Any], claim: dict[str, Any]) -> tuple[int, int] | None:
    if claim.get("extraction_activity") == "deterministic:structured_block":
        span = claim.get("source_span")
        return span[:2] if span else None
    # Prose extraction omits structured blocks. Ignore the same regions while
    # locating its citation, preserving line numbers for the original bytes.
    prose = STRUCTURED_CLAIMS_RE.sub(
        lambda match: "\n" * (len(match[0].splitlines()) - 1), source["text"])
    lines, body_offset = _frontmatter_lines(prose)
    subject = _normal_text(str(claim.get("subject", "")))
    value = _normal_text(str(claim.get("value", "")))
    body_lines = lines[body_offset:]
    matches: list[tuple[int, str]] = []
    for offset, line in enumerate(body_lines, body_offset + 1):
        normalized = _normal_text(line)
        if value and value in normalized:
            matches.append((offset, normalized))
    if not matches:
        return None
    for line_number, normalized in matches:
        if subject and subject in normalized:
            return line_number, line_number
    for line_number, line in matches:
        if '"value"' in line and value:
            return line_number, line_number
    return matches[0][0], matches[0][0]


def _claim_key(claim: dict[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(claim.get("scope", "")),
        claim_literal(claim.get("subject", "")),
        claim_literal(str(claim.get("relation", "")).replace(" ", "_")),
        claim_literal(claim.get("value", "")),
    )


def _date_in_period(value: str, start: str, end: str) -> bool:
    if not value:
        return False
    instant = parse_temporal_timestamp(value, field="effective_at")
    start_instant = parse_temporal_timestamp(start, field="since")
    end_instant = parse_temporal_timestamp(end, field="as_of")
    return bool(instant and start_instant and end_instant and start_instant <= instant <= end_instant)


def _add_item(
    section: list[tuple[str, int, dict[str, Any]]],
    citations: dict[str, dict[str, Any]],
    source: dict[str, Any],
    line_start: int,
    line_end: int,
    *,
    kind: str,
    effective_at: str = "",
    text: str | None = None,
) -> None:
    made = evidence_item(
        source,
        line_start,
        line_end,
        text=text,
        effective_at=effective_at,
        kind=kind,
    )
    if made is None:
        return
    item, citation = made
    citations[citation["id"]] = citation
    section.append((str(source["path"]), line_start, item))


def _candidate_claims(candidate: dict[str, Any]) -> list[dict[str, Any]]:
    return [claim for claim in candidate.get("claims", []) if isinstance(claim, dict)]


def _intact_array_line(source, admitted):
    """One slot for a shared line only if every object on it was admitted."""
    objects = [c for c, _ in admitted if c.get("source_span")]
    if len(objects) < 2 or len({c.get("valid_from") for c in objects}) != 1:
        return None
    spans = [c["source_span"] for c in objects]
    line = spans[0][0]
    if any(start != line or end != line for start, end, _ in spans):
        return None
    try:
        entries = json.loads(source["text"].splitlines()[line - 1])
    except json.JSONDecodeError:
        return None
    return line if isinstance(entries, list) and len(entries) == len(spans) else None


def _eligible_spans(claims, source, instant, conflicted, warnings):
    """Check every claim before grouping shared lines or admitting a page opening."""
    for claim in claims:
        if not current_claim(claim, instant) or _claim_key(claim) in conflicted:
            continue
        span = _claim_line_range(source, claim)
        if span is None:
            warnings.append(f"uncited_claim:{source['path']}")
            continue
        yield claim, span


def _decision_claims(
    candidates: list[dict[str, Any]],
    sources: dict[str, dict[str, Any]],
    conflicted: set[tuple[str, str, str, str]],
    citations: dict[str, dict[str, Any]],
    as_of: str,
    *,
    warnings: list[str],
) -> list[tuple[str, int, dict[str, Any]]]:
    result: list[tuple[str, int, dict[str, Any]]] = []
    instant = parse_temporal_timestamp(as_of, field="as_of")
    for candidate in candidates:
        path = str(candidate["path"])
        source = sources.get(path)
        if source is None or str(source.get("metadata", {}).get("type", "")).casefold() not in {"decision", "project"}:
            continue
        admitted = list(_eligible_spans(_candidate_claims(candidate), source, instant, conflicted, warnings))
        intact = _intact_array_line(source, admitted)
        shared_emitted = False
        for claim, span in admitted:
            if claim.get("source_span") and intact == span[0]:
                if shared_emitted:
                    continue
                shared_emitted = True
            _add_item(
                result,
                citations,
                source,
                span[0],
                span[1],
                kind="decision",
                text=claim["source_span"][2] if claim.get("source_span") and span[0] != intact else None,
                effective_at=str(claim.get("valid_from", "")),
            )
    return result


def _claim_changes(
    candidates: list[dict[str, Any]],
    sources: dict[str, dict[str, Any]],
    since: str,
    as_of: str,
    citations: dict[str, dict[str, Any]],
    *,
    warnings: list[str],
) -> list[tuple[str, int, dict[str, Any]]]:
    result: list[tuple[str, int, dict[str, Any]]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for candidate in candidates:
        path = str(candidate["path"])
        source = sources.get(path)
        if source is None:
            continue
        for claim in _candidate_claims(candidate):
            for field, kind in (("valid_from", "claim_started"), ("valid_until", "claim_ended")):
                change_at = str(claim.get(field) or candidate.get(field) or "")
                if not _date_in_period(change_at, since, as_of):
                    continue
                identity = (path, str(claim.get("claim_id", "")), kind, change_at)
                if identity in seen:
                    continue
                seen.add(identity)
                span = _claim_line_range(source, claim)
                if span is None:
                    warnings.append(f"uncited_change:{path}")
                    continue
                _add_item(
                    result,
                    citations,
                    source,
                    span[0],
                    span[1],
                    kind=kind,
                    text=claim["source_span"][2] if claim.get("source_span") else None,
                    effective_at=change_at,
                )
    return result


def _body_items(
    source: dict[str, Any],
    *,
    citations: dict[str, dict[str, Any]],
) -> tuple[list[tuple[str, int, dict[str, Any]]], list[tuple[str, int, dict[str, Any]]]]:
    lines, body_offset = _frontmatter_lines(str(source["text"]))
    questions: list[tuple[str, int, dict[str, Any]]] = []
    actions: list[tuple[str, int, dict[str, Any]]] = []
    question_section = False
    allow_actions = str(source.get("metadata", {}).get("status", "active")).casefold() not in _CLOSED_STATUS
    for index in range(body_offset, len(lines)):
        raw_line = lines[index]
        line = raw_line.rstrip("\r\n")
        heading = re.match(r"^\s{0,3}#{1,6}\s*(.*?)\s*#*\s*$", line)
        if heading:
            question_section = bool(re.fullmatch(r"(?:open\s+)?questions?", heading.group(1).strip(), re.IGNORECASE))
            continue
        line_number = index + 1
        if _ANY_CHECKBOX.match(line):
            if allow_actions and _CHECKBOX.match(line):
                _add_item(actions, citations, source, line_number, line_number, kind="checklist_action", text=line)
            continue
        if question_section and line.strip() and (
            line.rstrip().endswith("?")
            or re.match(r"^\s*(?:[-*+] |\d+\.\s+)\S", line)
        ):
            _add_item(questions, citations, source, line_number, line_number, kind="open_question", text=line)
    return questions, actions


def _metadata_actions(
    source: dict[str, Any],
    *,
    citations: dict[str, dict[str, Any]],
) -> list[tuple[str, int, dict[str, Any]]]:
    metadata = source.get("metadata", {})
    page_type = str(metadata.get("type", "")).casefold()
    status = str(metadata.get("status", "active")).casefold()
    if status not in _OPEN_STATUS or page_type not in {"task", "commitment"}:
        return []
    keys = {"task", "commitment", "next_action"}
    candidates = {key: str(metadata.get(key, "")).strip() for key in keys}
    wanted = {key for key, value in candidates.items() if value}
    if not wanted:
        return []
    lines, body_offset = _frontmatter_lines(str(source["text"]))
    result: list[tuple[str, int, dict[str, Any]]] = []
    for index, raw_line in enumerate(lines[:body_offset]):
        match = re.match(r"^\s*([A-Za-z0-9_-]+):\s*(.*?)\s*$", raw_line.rstrip("\r\n"))
        if match and match.group(1) in wanted:
            _add_item(
                result,
                citations,
                source,
                index + 1,
                index + 1,
                kind="explicit_commitment",
                text=raw_line.rstrip("\r\n"),
            )
    return result
