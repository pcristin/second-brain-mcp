"""Narrow dependencies for recall orchestration and signal ranking."""
from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .recall_request import RecallRequest


@dataclass(frozen=True)
class RecallContext:
    root: Path
    database_path: Path
    read_snapshot: Callable[[], AbstractContextManager[int]]
    ensure_recovered: Callable[[], None]
    embedding_model: str
    embedding_dimensions: int
    provider: str
    space_id: str
    gather_local: Callable[[RecallRequest], dict[str, Any]]
    semantic_results: Callable[..., list[dict[str, Any]]]
    embed_query: Callable[[str, float], list[float]]
    rank_signals: Callable[[RecallRequest, dict, list], dict]
    rerank: Callable[[str, list, int, float], list]
    verify_result: Callable[..., dict]
    rerank_candidate_cap: int
    target_seconds: float
    rerank_max_seconds: float


@dataclass(frozen=True)
class LocalRecallContext:
    validate_page_type: Callable[[str], str]
    ensure_fresh: Callable[[], bool]
    rebuild_index: Callable[[], Any]
    search_wiki: Callable[[str], list]
    entity_search: Callable[..., list]
    strong_entity_results: Callable[[list], list]
    type_intent_results: Callable[..., list]
    graph_results: Callable[..., list]
    list_recent: Callable[..., list]
    embedding_count: Callable[[], int]
    openai_enabled: bool
    scoped_search: Callable[[str, str], list] | None = None
    taxonomy_search: Callable[[RecallRequest], list] | None = None
    eligible_paths: Callable[..., set[str]] | None = None
    search_eligible: Callable[[str, set[str]], list] | None = None


@dataclass(frozen=True)
class RecallRankingContext:
    root: Path
    safe_path: Callable[[str], Path]
    page_metadata: Callable[..., dict]
    candidate_metadata: Callable[[str], dict | None]
    empty_candidate: Callable[[dict], dict]
    historical_intent: Callable[[str], bool]
    meta_intent: Callable[[str], bool]
    is_meta: Callable[[dict], bool]
    search_terms: Callable[[str], list[str]]
    lifecycle_rank: Callable[[float, list, dict, str], tuple[float, list]]
    status_rank: Callable[[float, list, dict, str], tuple[float, list]]

    resolved_page_metadata: Callable[..., dict] | None = None

    def canonical_page(self, path: str) -> Path:
        page = self.safe_path(path)
        if page != self.root / path:
            raise ValueError("temporal links must name canonical files")
        return page
