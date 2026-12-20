"""Review evidence parsing and final briefing assembly."""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from .project_briefing_content import (
    _CHECKBOX,
    _add_item,
    _candidate_claims,
    _claim_line_range,
    _claim_changes,
    _decision_claims,
    _body_items,
    _metadata_actions,
    _normal_text,
)
from .project_briefing import explicit_wiki_links
from .task_policy import briefing_actions

def _review_blocks(review_sources: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    from . import reviews

    blocks: dict[str, dict[str, Any]] = {}
    for path, source in review_sources.items():
        text = str(source["text"])
        matches = list(re.finditer(r"^##\s+(.+)$", text, flags=re.MULTILINE))
        lines = text.splitlines(keepends=True)
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            block = text[match.start() : end]
            heading = match.group(1).strip()
            line_start = text.count("\n", 0, match.start()) + 1
            block_line_count = max(1, len(block.splitlines()))
            line_end = min(len(lines), line_start + block_line_count - 1)
            review_id = reviews.review_id_for_block(heading, block)
            blocks[review_id] = {
                "source": source,
                "block": block,
                "line_start": line_start,
                "line_end": line_end,
                "status": reviews.review_status(block),
                "provenance": reviews.review_provenance(block),
            }
    return blocks


def _review_matches_project(
    block: dict[str, Any],
    *,
    selected: dict[str, Any],
    scope_is_unique: bool,
) -> bool:
    metadata = block["provenance"]
    selected_path = str(selected["path"])
    links = explicit_wiki_links(str(block["block"]))
    project_fields = {
        str(metadata.get(key, "")).strip()
        for key in ("project_path", "canonical_project_path", "project")
        if metadata.get(key)
    }
    if selected_path in links or selected_path in project_fields:
        return True
    if scope_is_unique and str(selected.get("scope", "")):
        explicit_scope = str(metadata.get("scope") or metadata.get("project_scope") or "").strip()
        if not explicit_scope:
            match = re.search(r"^- (?:Project )?Scope:\s*(\S.*?)\s*$", str(block["block"]), flags=re.MULTILINE | re.IGNORECASE)
            explicit_scope = match.group(1) if match else ""
        return explicit_scope == str(selected["scope"])
    return False


def _review_is_external(block: dict[str, Any]) -> bool:
    metadata = block["provenance"]
    source_path = str(metadata.get("source_path", "")).replace("\\", "/")
    return bool(
        metadata.get("source_uri")
        or metadata.get("source_uri_hash")
        or source_path.startswith(("raw/", "wiki/sources/"))
        or str(metadata.get("trust_zone", "")).casefold() in {"external", "untrusted"}
    )


def _review_body_lines(block: str, start_line: int) -> list[tuple[int, str]]:
    lines = block.splitlines()
    result: list[tuple[int, str]] = []
    context = False
    for offset, line in enumerate(lines):
        absolute_line = start_line + offset
        if line.startswith("## "):
            context = False
            continue
        if line.startswith("- Context:"):
            context = True
            result.append((absolute_line, line))
            continue
        if line.startswith(("- Review ID:", "- Status:", "- Privacy:", "- Provenance JSON:", "- Resolved by:", "- Resolution:", "- Memory:")):
            context = False
        if context and line.strip():
            result.append((absolute_line, line))
        if re.match(r"^\s*(?:[-*+]|\d+\.)\s+\[\s\]\s+\S", line):
            result.append((absolute_line, line))
    return list(dict.fromkeys(result))


def build_project_briefing(
    request: dict[str, Any],
    *,
    selected: dict[str, Any],
    selected_documents: list[dict[str, Any]],
    selection: dict[str, Any],
    review_items: list[dict[str, Any]],
    review_sources: dict[str, dict[str, Any]],
    scope_is_unique: bool,
    generation: int,
    coverage: dict[str, Any],
    warnings: list[str],
    partial_reviews: bool = False,
    include_recorded_candidates: bool = False,
    task_states: Mapping[str, str] | None = MappingProxyType({}),
) -> dict[str, Any]:
    sources = {str(item["path"]): item for item in selected_documents}
    candidates_by_path = {str(item["path"]): item for item in selection["current"]}
    all_candidates = [*selection["current"], *selection["historical"]]
    warnings.extend(selection.get("warnings", []))
    conflicts = list(selection.get("conflicts", []))
    conflict_keys: set[tuple[str, str, str, str]] = set()
    for conflict in conflicts:
        for value in conflict.get("values", []):
            key = (
                _normal_text(str(conflict.get("scope", ""))),
                _normal_text(str(conflict.get("subject", ""))),
                _normal_text(str(conflict.get("relation", "")).replace(" ", "_")),
                _normal_text(str(value.get("value", ""))),
            )
            conflict_keys.add(key)

    citations: dict[str, dict[str, Any]] = {}
    decisions = _decision_claims(
        list(selection["current"]),
        sources,
        conflict_keys,
        citations,
        request["as_of"],
        warnings=warnings,
    )
    if include_recorded_candidates:
        from .briefing_candidates import recorded_decision_candidates
        decisions.extend(recorded_decision_candidates(
            selection['current'], sources, citations, as_of=request['as_of'], conflicted=conflict_keys,
        ))
    questions: list[tuple[str, int, dict[str, Any]]] = []
    actions: list[tuple[str, int, dict[str, Any]]] = []
    for candidate in selection["current"]:
        source = sources.get(str(candidate["path"]))
        if source is None:
            continue
        doc_questions, doc_actions = _body_items(source, citations=citations)
        questions.extend(doc_questions)
        actions.extend(briefing_actions(source, doc_actions, task_states))
        actions.extend(_metadata_actions(source, citations=citations))

    changes: list[tuple[str, int, dict[str, Any]]] = []
    if request["since"]:
        changes = _claim_changes(
            all_candidates,
            sources,
            request["since"],
            request["as_of"],
            citations,
            warnings=warnings,
        )

    conflict_groups: list[dict[str, Any]] = []
    for conflict in conflicts:
        items: list[tuple[str, int, dict[str, Any]]] = []
        for value in conflict.get("values", []):
            for path in value.get("paths", []):
                candidate = candidates_by_path.get(str(path))
                source = sources.get(str(path))
                if candidate is None or source is None:
                    continue
                for claim in _candidate_claims(candidate):
                    if (
                        _normal_text(str(claim.get("subject", ""))) != _normal_text(str(conflict.get("subject", "")))
                        or _normal_text(str(claim.get("relation", "")).replace(" ", "_")) != _normal_text(str(conflict.get("relation", "")).replace(" ", "_"))
                        or _normal_text(str(claim.get("value", ""))) != _normal_text(str(value.get("value", "")))
                    ):
                        continue
                    span = _claim_line_range(source, claim)
                    if span is None:
                        warnings.append(f"uncited_conflict:{path}")
                        continue
                    _add_item(items, citations, source, span[0], span[1], kind="conflict", effective_at=str(claim.get("valid_from", "")))
        if items:
            conflict_groups.append({
                "subject": str(conflict.get("subject", "")),
                "relation": str(conflict.get("relation", "")),
                "scope": str(conflict.get("scope", "")),
                "items": [entry[2] for entry in sorted(items, key=lambda entry: (entry[0], entry[1]))],
            })

    review_blocks = _review_blocks(review_sources)
    reviews_in_scope = 0
    reviews_excluded = 0
    for item in review_items:
        review_id = str(item.get("review_id", ""))
        block = review_blocks.get(review_id)
        if block is None or not _review_matches_project(block, selected=selected, scope_is_unique=scope_is_unique):
            reviews_excluded += 1
            continue
        if _review_is_external(block):
            reviews_excluded += 1
            continue
        reviews_in_scope += 1
        source = block["source"]
        for line_number, line in _review_body_lines(block["block"], block["line_start"]):
            if _CHECKBOX.match(line):
                _add_item(actions, citations, source, line_number, line_number, kind="review_action", text=line)
            elif item.get("status") in {"unresolved", "open", "pending"} and line.strip().endswith("?"):
                _add_item(questions, citations, source, line_number, line_number, kind="review_question", effective_at=str(item.get("created_at", "")), text=line)
            elif item.get("status") == "resolved" and line.startswith(("- Resolution:", "- Resolved by:")):
                _add_item(decisions, citations, source, line_number, line_number, kind="review_resolution", effective_at=str(item.get("created_at", "")), text=line)
    if reviews_excluded:
        warnings.append(f"unrelated_reviews_excluded:{reviews_excluded}")
    coverage["reviews_in_scope"] = reviews_in_scope
    coverage["reviews_excluded"] = reviews_excluded
    if partial_reviews:
        warnings.append("review_coverage_partial")

    limit = int(request["limit"])
    def ordered(items: list[tuple[str, int, dict[str, Any]]], *, recent_first: bool = False,
                for_verification: bool = False) -> list[dict[str, Any]]:
        from .briefing_policy import ordered_evidence
        sorted_items = ordered_evidence(items, recent_first=recent_first)
        if include_recorded_candidates and for_verification:
            from .read_verification import MAX_SOURCES
            from .briefing_claim_spans import split_decision_candidates
            from .briefing_policy import diverse_evidence

            sorted_items = split_decision_candidates(sorted_items)

            def admissible(item):
                paths = {citations.get(cid, {}).get('path', '') for cid in item['citation_ids']}
                return (bool(item['text'].strip()) and len(item['text']) <= 1200
                        and 0 < len(paths) <= MAX_SOURCES
                        and all(path.startswith('wiki/') for path in paths))

            # Admit bounded exact spans first, then give each source a turn.
            # Unsafe oversized blocks remain intact for explicit withholding.
            eligible = [item for item in sorted_items if admissible(item)]
            withheld = [item for item in sorted_items if not admissible(item)]
            sorted_items = diverse_evidence(eligible, citations) + withheld
        if len(sorted_items) > limit:
            coverage["truncated"] = True
        return sorted_items[:limit]

    ordered_decisions = ordered(decisions, recent_first=True, for_verification=True)
    ordered_changes = ordered(changes)
    ordered_questions = ordered(questions)
    ordered_actions = ordered(actions, for_verification=True)
    limited_conflicts = conflict_groups[:limit]
    if len(conflict_groups) > limit:
        coverage["truncated"] = True
    from .briefing_overview import build_evidence_overview
    overview = build_evidence_overview(selected_documents, selection, as_of=request['as_of'],
                                       limit=limit, citations=citations)
    returned_items = [
        *ordered_decisions,
        *ordered_changes,
        *ordered_questions,
        *ordered_actions,
        *overview['items'],
        *(item for group in limited_conflicts for item in group["items"]),
    ]
    used_citations = {
        identifier for item in returned_items for identifier in item["citation_ids"]
    }
    if coverage.get("truncated"):
        warnings.append("briefing_evidence_truncated")
    return {
        "project": str(selected["path"]),
        "as_of": request["as_of"],
        "since": request["since"],
        "comparison_period": request["comparison_period"],
        "current_decisions": ordered_decisions,
        "changes": ordered_changes,
        "open_questions": ordered_questions,
        "next_actions": ordered_actions,
        "conflicts": limited_conflicts,
        "evidence_overview": overview,
        "citations": sorted(
            (item for identifier, item in citations.items() if identifier in used_citations),
            key=lambda item: (item["path"], item["line_start"], item["line_end"]),
        ),
        "coverage": coverage,
        "warnings": list(dict.fromkeys(warnings)),
    }
