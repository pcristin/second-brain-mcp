"""Recall fusion keeps correlated metadata votes from overwhelming direct matches."""
from typing import Any

from .retrieval import reciprocal_rank_fusion


def fuse_recall_evidence(
    ranked_sources: list[tuple[str, list[dict[str, Any]], float]],
    *, label_only: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    rank_constant = 60
    fused = reciprocal_rank_fusion(ranked_sources, rank_constant=rank_constant)
    weights = {signal: weight for signal, _items, weight in ranked_sources}
    independent_entity_paths = {
        item["path"]
        for signal, items, _weight in ranked_sources if signal == "entity"
        for item in items if int(item.get("entity_score", 0)) > 1
    }
    for path, item in fused.items():
        if label_only and path in label_only:
            # FTS also indexes labels. If the excerpt supports no additional
            # query words, count the proportional subject bonus just once.
            for signal in ("taxonomy", "lexical"):
                if signal in item["ranks"]:
                    item["score"] -= weights[signal] / (rank_constant + item["ranks"][signal])
        # Multiple distinct query entities supply additional evidence beyond
        # a shared project name; preserve their established RRF contribution.
        if path in independent_entity_paths:
            continue
        # Entity, decision type and graph neighborhoods frequently express the
        # same project membership. Keep the strongest vote, retaining all signal
        # labels for diagnostics, instead of counting it three times.
        metadata_votes = [
            weights[signal] / (rank_constant + item["ranks"][signal])
            for signal in ("entity", "type", "graph")
            if signal in item["ranks"]
        ]
        if metadata_votes:
            item["score"] -= sum(metadata_votes) - max(metadata_votes)
    return fused
