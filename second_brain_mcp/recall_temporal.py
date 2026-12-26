"""Bounded temporal filtering and explicit-link expansion for recall."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from functools import cache
from typing import Any

from .temporal_claim_cache import TEMPORAL_CLAIMS
from .frontmatter import parse_frontmatter, strip_frontmatter
from .recall_request import RecallRequest
from .pr_identity import restrict_selection
from .temporal_selection import (
    MAX_TEMPORAL_CHAIN_NODES,
    TRUSTED_SUPERSESSION_ZONES,
    expand_temporal_chain,
    frontmatter_path_list,
    normalize_temporal_timestamp,
    select_current,
)
from .trust_policy import can_influence_default_recall, trust_zone_for_path
from .taxonomy_filters import TaxonomyFilter, temporal_filter_paths


def prepare_temporal_candidates(
    context: Any,
    paths: list[str],
    request: RecallRequest,
) -> dict[str, Any]:
    metadata_by_path: dict[str, dict[str, Any]] = {}
    unique_paths = list(dict.fromkeys(path for path in paths if path))
    if request.project_paths is not None:
        unique_paths = [path for path in unique_paths if path in request.project_paths]
    filtered = TaxonomyFilter.parse(request.category, request.tags, request.tag_match).active
    trusted, reverse_successors = (
        temporal_filter_paths(context, check_all_paths=filtered) if unique_paths else (set(), {})
    )

    @cache
    def canonical_page(path):
        # A validated byte manifest alone cannot distinguish an identical
        # symlink target. Check each consulted path in this read snapshot.
        try:
            return context.canonical_page(path)
        except (OSError, ValueError):
            return None

    if filtered:
        unique_paths = [path for path in unique_paths if path in trusted and canonical_page(path) is not None]

    def load_candidate(rel_path: str) -> dict[str, Any] | None:
        page = canonical_page(rel_path)
        if page is None:
            return None
        try:
            page_text = page.read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            return None
        metadata = parse_frontmatter(page_text) or {}
        zone = trust_zone_for_path(rel_path, metadata)
        if not can_influence_default_recall(zone):
            return None
        if str(metadata.get("retracted_at") or "").strip():
            return None
        try:
            if context.resolved_page_metadata:
                page_metadata = context.resolved_page_metadata(rel_path, page, page_text, metadata)
            else:
                page_metadata = context.page_metadata(rel_path, text=page_text)
            claims = TEMPORAL_CLAIMS.claims(rel_path, page_text)
        except (OSError, ValueError):
            return None
        links = {key: frontmatter_path_list(page_text, key) for key in ('supersedes', 'superseded_by')}
        if filtered:
            for key, targets in links.items():
                allowed = [target for target in targets if target in trusted and canonical_page(target) is not None]
                if allowed != targets:
                    page_metadata[key] = json.dumps(allowed) if allowed else ''
                    links[key] = allowed
        scope = str(metadata.get("scope") or "global")
        successors = reverse_successors.get((scope, rel_path), ()) if zone in TRUSTED_SUPERSESSION_ZONES else ()
        successors = [path for path in successors if canonical_page(path) is not None]
        metadata_by_path[rel_path] = page_metadata
        return {
            "path": rel_path,
            "scope": scope,
            "content": strip_frontmatter(page_text),
            "title": page_metadata["title"],
            "valid_from": metadata.get("valid_from", ""),
            "valid_until": metadata.get("valid_until", ""),
            "supersedes": links["supersedes"],
            "superseded_by": list(dict.fromkeys([*links["superseded_by"], *successors])),
            "status": str(metadata.get("status") or "active"),
            "trust_zone": str(zone),
            "confidence": str(metadata.get("confidence") or "medium"),
            "claims": [vars(claim).copy() for claim in claims],
        }

    initial_paths = unique_paths[:MAX_TEMPORAL_CHAIN_NODES]
    initial = [
        candidate
        for path in initial_paths
        if (candidate := load_candidate(path)) is not None
    ]
    expanded, expansion_warnings = expand_temporal_chain(initial, load_candidate)
    as_of = request.as_of or datetime.now(timezone.utc).isoformat()
    as_of = normalize_temporal_timestamp(as_of, field="as_of")
    selected = select_current(
        expanded,
        as_of=as_of,
        scope=request.scope or "",
    )
    if "supersession_traversal_limit:64" in expansion_warnings:
        # A successor outside the traversal budget may have ended this record.
        loaded = {item['path'] for item in expanded}
        unresolved = {item['path'] for item in expanded if set(item['superseded_by']) - loaded}
        selected['current'] = [item for item in selected['current'] if item['path'] not in unresolved]
        for path in unresolved:
            metadata_by_path.pop(path, None)
    warnings = list(expansion_warnings)
    if len(unique_paths) > MAX_TEMPORAL_CHAIN_NODES:
        warnings.append("supersession_traversal_limit:64")
    warnings.extend(selected["warnings"])
    selected["warnings"] = list(dict.fromkeys(warnings))
    if request.project_paths is not None:
        # An outside successor can retire an old member without becoming an in-project hit.
        for key in ("current", "historical"):
            selected[key] = [item for item in selected[key] if item["path"] in request.project_paths]
        restrict_selection(selected, request.project_paths)
    return {
        "selection": selected,
        "metadata_by_path": metadata_by_path,
        "candidates_by_path": {str(item["path"]): item for item in expanded},
        "as_of": as_of,
    }


def selected_recall_paths(
    selection: dict[str, Any],
    *,
    historical_intent: bool,
    explicit_as_of: bool,
) -> dict[str, str]:
    states = {str(item["path"]): "current" for item in selection["current"]}
    if not historical_intent and not explicit_as_of:
        for item in selection["historical"]:
            if item.get("temporal_state") == "future":
                states[str(item["path"])] = "future"
        return states
    if not historical_intent or explicit_as_of:
        return states
    for item in selection["historical"]:
        state = str(item.get("temporal_state", ""))
        if state in {"past", "superseded"}:
            states[str(item["path"])] = state
    return states


def linked_query_paths(paths: set[str], candidates: dict[str, dict]) -> set[str]:
    """Trace real hits through the already bounded, same-scope temporal graph."""
    found = paths.intersection(candidates)
    pending = list(found)
    while pending:
        page = candidates[pending.pop()]
        for path in (*page["supersedes"], *page["superseded_by"]):
            if path in found or path not in candidates:
                continue
            if candidates[path]["scope"] == page["scope"]:
                found.add(path)
                pending.append(path)
    return found


WIKI_NAVIGATION = "Related: [[Wiki Index]]"


def recall_candidate_snippet(candidate: dict[str, Any]) -> str:
    body = str(candidate.get("content", ""))
    lines = [
        " ".join(line.split())
        for line in body.splitlines()
        if line.strip()
        and line.strip() != WIKI_NAVIGATION
        and not line.lstrip().startswith(("#", "```", "---"))
    ]
    return " ".join(lines)[:240]
