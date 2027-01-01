"""Signal fusion, temporal filtering, and final recall ranking."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import zip_longest
from .recall_context import RecallRankingContext
from typing import Any

from .recall_request import RecallRequest
from .recall_abstention import missing_detail
from .pr_identity import PR_REF, restrict_candidates
from . import recall_enrichment
from .taxonomy_filters import TaxonomyFilter
from .recall_fusion import fuse_recall_evidence
from .recall_evidence import direct_evidence, identifiers, is_probe, weak_identifier_lookup
from .retrieval import apply_term_coverage_rank
from .memory_taxonomy import taxonomy_coverage, taxonomy_query_terms, taxonomy_score
from .recall_temporal import (
    WIKI_NAVIGATION,
    linked_query_paths,
    prepare_temporal_candidates,
    recall_candidate_snippet,
    selected_recall_paths,
)


def rank_recall_signals(
    context: RecallRankingContext,
    request: RecallRequest,
    local_signals: dict[str, Any],
    semantic_results: list[dict[str, Any]],
) -> dict[str, Any]:
    selected = TaxonomyFilter.parse(request.category, request.tags, request.tag_match)
    query_text = request.query
    safe_limit = request.limit
    allowed_types = local_signals["allowed_types"]
    lexical = local_signals["lexical"]
    ranked_entity_results = local_signals["entity"]
    type_results = local_signals["type"]
    graph_results = local_signals.get("graph", [])
    taxonomy_results = local_signals.get("taxonomy", [])
    recent_items = local_signals["recent"]
    missing_signals = list(local_signals["missing_signals"])
    if (not any((lexical, ranked_entity_results, type_results, graph_results, taxonomy_results))
            and weak_identifier_lookup(query_text, semantic_results)):
        semantic_results = []
        missing_signals.append("weak_identifier_match")
    candidates: dict[str, dict[str, Any]] = {}

    for item in semantic_results:
        candidates[item["path"]] = {
            "path": item["path"],
            "title": item["title"],
            "snippet": item.get("snippet", ""),
            "semantic_score": float(item.get("score", 0.0)),
            "lexical_score": 0.0,
            "recent_score": 0.0,
            "signals": ["semantic"],
        }

    max_lexical = max([item["score"] for item in lexical] or [1])
    for item in lexical:
        existing = candidates.setdefault(
            item["path"],
            context.empty_candidate(item),
        )
        existing["lexical_score"] = float(item["score"]) / max_lexical
        if item.get("snippets"):
            existing["snippet"] = item["snippets"][0]["text"]
        if "lexical" not in existing["signals"]:
            existing["signals"].append("lexical")

    for signal, items in (
        ("taxonomy", taxonomy_results),
        ("entity", ranked_entity_results),
        ("type", type_results),
        ("graph", graph_results),
    ):
        for item in items:
            existing = candidates.setdefault(
                item["path"],
                context.empty_candidate(item),
            )
            if not existing.get("snippet") and item.get("snippet"):
                existing["snippet"] = item["snippet"]
            if signal not in existing["signals"]:
                existing["signals"].append(signal)

    query_paths = set(candidates)
    for rank, item in enumerate(recent_items):
        existing = candidates.setdefault(
            item["path"],
            context.empty_candidate(item),
        )
        existing["recent_score"] = max(
            0.0,
            1.0 - (rank / max(safe_limit * 2, 10)),
        )
        if "recent" not in existing["signals"]:
            existing["signals"].append("recent")

    # Share the bounded temporal candidate budget. A common category alone
    # can have more results than the entire traversal allows.
    primary = [item["path"] for row in zip_longest(lexical, semantic_results, taxonomy_results)
               for item in row if item is not None]
    hints = local_signals.get("local_hints")
    extra = recall_enrichment.vetted(context.root, hints, local_signals.get("local_hashes", {}))
    temporal = prepare_temporal_candidates(context, [*primary, *candidates, *extra], request)
    supported = linked_query_paths(query_paths, temporal["candidates_by_path"])
    original = supported.copy()
    selection = temporal["selection"]
    if extra and not selection["conflicts"]:
        for path, snippet in extra.items():
            if path not in temporal["candidates_by_path"] or path not in temporal["metadata_by_path"]:
                continue
            if path not in supported:
                meta = temporal["metadata_by_path"][path]
                candidates[path] = context.empty_candidate(
                    {"path": path, "title": meta["title"], "snippet": snippet}
                )
            supported.add(path)
    historical = context.historical_intent(query_text)
    selected_states = selected_recall_paths(
        selection,
        historical_intent=historical,
        explicit_as_of=request.as_of is not None,
    )
    candidates = {
        path: candidate
        for path, candidate in candidates.items()
        if path in selected_states
    }
    supersession_results = []
    for path, state in selected_states.items():
        temporal_candidate = temporal["candidates_by_path"].get(path)
        metadata = temporal["metadata_by_path"].get(path)
        if temporal_candidate is None or metadata is None:
            continue
        if path not in candidates:
            candidate = context.empty_candidate(
                {
                    "path": path,
                    "title": metadata["title"],
                    "snippet": recall_candidate_snippet(temporal_candidate),
                }
            )
            candidate["signals"] = ["supersession"]
            candidates[path] = candidate
            supersession_results.append({"path": path})
        elif path in original and path not in query_paths:
            supersession_results.append({"path": path})
        snippet = (candidates[path].get("snippet") or "").strip()
        if path in supported and snippet in {"", WIKI_NAVIGATION}:
            candidates[path]["snippet"] = recall_candidate_snippet(temporal_candidate)
        candidates[path]["temporal_state"] = state

    metadata_cache: dict[str, dict[str, Any]] = temporal["metadata_by_path"]
    if selected.active:
        candidates = {path: item for path, item in candidates.items()
                      if selected.matches(metadata_cache.get(path) or context.candidate_metadata(path) or {})}
        eligible_conflicts = []
        for conflict in selection['conflicts']:
            values = [{**value, 'paths': [path for path in value['paths']
                       if selected.matches(metadata_cache.get(path) or {})]}
                      for value in conflict['values']]
            values = [value for value in values if value['paths']]
            if len(values) > 1:
                eligible_conflicts.append({**conflict, 'values': values})
        selection['conflicts'] = eligible_conflicts
    candidates = restrict_candidates(query_text, request.scope, candidates, temporal,
                                     project_selected=request.project_paths is not None)
    from .corrections import restrict
    candidates = restrict(context.root,candidates,temporal,request.as_of)
    if requested_prs := {m[1] for m in PR_REF.finditer(query_text)}:
        # Short identifiers can be absent from the lexical index. A matching
        # explicit title is a direct hit even if discovered via recency.
        for path, candidate in candidates.items():
            doc = temporal["candidates_by_path"][path]
            ref = PR_REF.search(doc["title"])
            if ref and ref[1] in requested_prs and path not in supported:
                supported.add(path)
                candidate["snippet"] = recall_candidate_snippet(doc)
                candidate["signals"].append("identifier")
    subject_terms = taxonomy_query_terms(query_text)
    title_ranked = []
    query_terms = context.search_terms(query_text)
    query_term_set = set(query_terms)
    query_ids = identifiers(query_terms)
    id_matches = set()
    subject_matches = {}
    label_only = set()
    for candidate in candidates.values():
        metadata = metadata_cache.get(candidate["path"])
        if metadata is None:
            metadata = context.candidate_metadata(candidate["path"])
        if metadata is None:
            continue
        metadata_cache[candidate["path"]] = metadata
        path = candidate["path"]
        match = min(1.0, taxonomy_score(subject_terms, metadata))
        if match:
            coverage, remaining = taxonomy_coverage(query_terms, metadata)
            subject_matches[path] = match * coverage
            if remaining and remaining.isdisjoint(context.search_terms(
                f"{metadata['title']}\n{candidate['snippet']}"
            )):
                label_only.add(path)
        title_lower = metadata["title"].lower()
        matched_terms = query_term_set.intersection(context.search_terms(title_lower))
        if query_ids & matched_terms:
            id_matches.add(path)
        overlap = len(matched_terms)
        if overlap:
            exact_bonus = 2 if query_text.lower() in title_lower else 0
            title_ranked.append(
                {
                    **candidate,
                    "title_rank_score": exact_bonus + overlap,
                }
            )
    title_ranked = sorted(
        title_ranked,
        key=lambda item: (-item["title_rank_score"], item["path"]),
    )
    fusion = fuse_recall_evidence(
        [
            ("semantic", semantic_results, 1.0),
            ("taxonomy", taxonomy_results, 1.0),
            ("lexical", lexical, 1.0),
            ("entity", ranked_entity_results, 1.4),
            ("type", type_results, 1.0),
            ("graph", graph_results, 0.5),
            ("recent", recent_items, 0.15),
            ("title", title_ranked, 0.75),
            ("supersession", supersession_results, 0.75),
        ],
        label_only=label_only,
    )

    ranked = []
    demote_meta_context = (
        query_text and not context.meta_intent(query_text)
    )
    for candidate in candidates.values():
        metadata = (
            metadata_cache.get(candidate["path"])
            or context.candidate_metadata(candidate["path"])
        )
        if metadata is None:
            continue
        if allowed_types and metadata["page_type"] not in allowed_types:
            continue
        fused = fusion.get(
            candidate["path"],
            {
                "score": 0.0,
                "rank_signals": candidate["signals"],
            },
        )
        signals = fused["rank_signals"] or candidate["signals"]
        score = fused["score"]
        path = candidate["path"]
        score += direct_evidence(candidate, fused.get("ranks", {}),
                                 use_lexical=len(query_terms) >= 3 and path not in label_only,
                                 exact_id=path in id_matches)
        if path in id_matches:
            signals = [*signals, "identifier"]
        match = subject_matches.get(candidate["path"])
        if match:
            score += 0.05 * match
            if "taxonomy" not in signals:
                signals = [*signals, "taxonomy"]
        score, signals = apply_term_coverage_rank(
            score, signals, query_terms,
            f"{metadata['title']}\n{candidate.get('snippet', '')}",
        )
        if demote_meta_context and context.is_meta(metadata):
            score *= 0.65
        if metadata["page_type"] == "log" and is_probe(metadata["title"], query_term_set):
            score *= 0.1
            signals = [*signals, "demoted_probe"]
        score, signals = context.lifecycle_rank(
            score,
            signals,
            metadata,
            query_text,
        )
        score, signals = context.status_rank(
            score,
            signals,
            metadata,
            query_text,
        )
        ranked.append(
            {
                **metadata,
                "snippet": candidate.get("snippet", ""),
                "score": score,
                "semantic_score": candidate["semantic_score"],
                "lexical_score": candidate["lexical_score"],
                "recent_score": candidate["recent_score"],
                "rank_signals": signals,
                "reason": "matched by " + ", ".join(signals),
                "temporal_state": candidate.get("temporal_state", "current"),
            }
        )

    ranked = sorted(
        ranked,
        key=lambda item: (-item["score"], item["path"]),
    )
    recent_paths = {
        item["path"] for item in recent_items[:safe_limit]
    }
    recent_context = [item for item in ranked if item["path"] in recent_paths]
    if query_text:
        ranked = [item for item in ranked if item["path"] in supported]
    discovery = {}
    if extra and not selection["conflicts"]:
        hints = hints.restrict(extra.keys() & temporal["metadata_by_path"].keys())
        ranked = recall_enrichment.merge(ranked, hints, original)
        discovery = {"local_search": {"translated": bool(hints.translated), "candidates": len(hints.paths()),
                                      "weak_match": hints.weak}}
    abstention = {}
    notice = ("Scope matches explicit metadata only; an empty result does not establish absence of unscoped or unchecked reports."
              if request.scope else "Ranking is relevance, not factual verification.")
    # Internal answer and source verification calls use an existing index
    # and need the unmodified pool for their own evidence checks.
    # Keep the historical selection intact when the request asks about
    # an earlier version that matched the query.
    previous = {p["path"] for p in selection["historical"]
                if p["path"] in query_paths and p.get("temporal_state") in {"past", "superseded"}}
    if (request.mode == "fast" and request.refresh_index and lexical
            and not local_signals.get("incomplete_lookup") and not semantic_results and not discovery
            and not (historical and previous) and not selection["conflicts"] and not requested_prs and not query_ids):
        detail = missing_detail(query_text, ranked[:safe_limit * 2], temporal["candidates_by_path"], previous)
        if detail:
            # Both lists feed verification. Leave the independent recent list
            # available for browsing and clear the internal list as well.
            ranked = []
            notice = (f"The search found too little evidence for the requested {detail}. "
                      "To browse the topic, retry with keywords and the same filters. " + notice)
            abstention = {"abstention": {"reason": "missing_detail", "detail": detail}}
    return {
        "mode": "hybrid" if semantic_results or discovery else "lexical_only",
        "query": query_text,
        "recommended_context": ranked[:safe_limit],
        "recent_context": recent_context,
        "related_context": ranked[safe_limit : safe_limit * 2],
        "missing_signals": missing_signals,
        "scope": request.scope,
        "retrieval_selection": {
            **discovery,
            **abstention,
            **({"project_id": request.project_id, "project_filter": "registered_wiki"}
               if request.project_id else {}),
            "scope_filter": "exact_metadata" if request.scope else "unfiltered",
            "scope_match": ("matched" if ranked else "none") if request.scope else "not_requested",
            "selected_candidates": len(ranked),
            "notice": notice,
        },
        "temporal_as_of": temporal["as_of"],
        "conflicts": selection["conflicts"],
        "temporal_warnings": selection["warnings"],
        "_ranked_context": ranked,
        "_recent_paths": list(recent_paths),
    }


@dataclass(frozen=True)
class RecallRankingService:
    context: RecallRankingContext

    def rank(self, request: RecallRequest, local: dict, semantic: list) -> dict:
        return rank_recall_signals(self.context, request, local, semantic)


def empty_recall_candidate(item: dict[str, Any]) -> dict[str, Any]:
    return {"path": item["path"], "title": item["title"],
            "snippet": item.get("snippet", ""), "semantic_score": 0.0,
            "lexical_score": 0.0, "recent_score": 0.0, "signals": []}
