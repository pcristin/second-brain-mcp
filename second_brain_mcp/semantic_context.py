"""Dependencies for semantic retrieval, hybrid fusion and result ranking."""
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from typing import Any, Callable, Iterable
from .embedding_lineage import EmbeddingLineage


@dataclass(frozen=True)
class SemanticSearchContext:
    database_path: Path
    ensure_recovered: Callable[[], object]
    model: Callable[[], str]
    dimensions: Callable[[], int]
    lineage: Callable[[], EmbeddingLineage]
    require_provider: Callable[[], None]
    ensure_schema: Callable[[sqlite3.Connection], None]
    is_fresh: Callable[[sqlite3.Connection], bool]
    reindex: Callable[[], dict]
    client: Callable[[], Any]
    embed: Callable[[Any, str, str, int], list[float]]
    norm: Callable[[list[float]], float]
    decode: Callable[[bytes, int], list[float]]
    cosine: Callable[..., float]
    candidate_limit: Callable[[], int]
    rank: Callable[..., list[dict]]
    rerank: Callable[..., list[dict]]


@dataclass(frozen=True)
class HybridSearchContext:
    provider_enabled: bool
    lexical: Callable[[str], list[dict]]
    entity: Callable[..., list[dict]]
    strong_entities: Callable[[list[dict]], list[dict]]
    type_intent: Callable[..., list[dict]]
    fusion: Callable[..., dict]
    combine: Callable[..., dict]
    rank: Callable[..., list[dict]]
    semantic: Callable[..., list[dict]]
    candidate_limit: Callable[[], int]
    rerank: Callable[..., list[dict]]


@dataclass(frozen=True)
class SemanticRankingContext:
    search_terms: Callable[[str], list[str]]
    page_metadata: Callable[[str], dict]
    infer_page_type: Callable[[str], str]
    status_rank: Callable[..., tuple]
    metadata: Callable[[dict], dict] | None = None
    is_artifact: Callable[[dict], bool] | None = None
