"""Embedding and recall provider policy without external calls."""
from dataclasses import dataclass
import math
import os
from typing import Any
from .embedding_lineage import EmbeddingLineage, resolve_embedding_lineage
from .vault_support import (
    LOCAL_EMBEDDING_MODEL, DEFAULT_EMBEDDING_MODEL, DEFAULT_EMBEDDING_DIMENSIONS,
    AUTO_EMBEDDINGS_ENV, AUTO_EMBEDDING_LIMIT_ENV, DEFAULT_AUTO_EMBEDDING_LIMIT,
    MAX_AUTO_EMBEDDING_LIMIT, AUTO_EMBEDDING_SYNC_ENV, DEFAULT_RERANK_MODEL,
    DEFAULT_RERANK_FALLBACK_MODEL, DEFAULT_RERANK_LIMIT, BALANCED_HARD_DEADLINE_SECONDS,
    DEFAULT_BALANCED_TARGET_SECONDS, DEFAULT_RERANK_STAGE_CAP_SECONDS)


@dataclass(frozen=True)
class EmbeddingConfiguration:
    configured_model: str | None = None
    configured_dimensions: int | None = None
    configured_client: Any = None

    def model(self) -> str:
        if self.configured_model:
            if self.configured_model == LOCAL_EMBEDDING_MODEL:
                raise ValueError("local embedding backend has been removed; use OpenAI embeddings")
            return self.configured_model
        configured = os.environ.get("SECOND_BRAIN_EMBEDDING_MODEL")
        if configured:
            if configured == LOCAL_EMBEDDING_MODEL:
                raise ValueError("local embedding backend has been removed; use OpenAI embeddings")
            return configured
        return DEFAULT_EMBEDDING_MODEL


    def dimensions(self) -> int:
        raw = self.configured_dimensions if self.configured_dimensions is not None else os.environ.get("SECOND_BRAIN_EMBEDDING_DIMENSIONS", DEFAULT_EMBEDDING_DIMENSIONS)
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("SECOND_BRAIN_EMBEDDING_DIMENSIONS must be an integer") from exc
        if value < 1:
            raise ValueError("SECOND_BRAIN_EMBEDDING_DIMENSIONS must be positive")
        return value


    def lineage(self, model=None, dimensions=None) -> EmbeddingLineage:
        return resolve_embedding_lineage(self.configured_client,
            (model or self.model)(), (dimensions or self.dimensions)())


class ProviderPolicy:
    @staticmethod
    def auto_mode() -> str:
        mode = os.environ.get(AUTO_EMBEDDINGS_ENV, "").strip().lower()
        if mode == "local":
            return "off"
        return mode or "off"


    @staticmethod
    def auto_limit() -> int:
        raw = os.environ.get(AUTO_EMBEDDING_LIMIT_ENV, DEFAULT_AUTO_EMBEDDING_LIMIT)
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{AUTO_EMBEDDING_LIMIT_ENV} must be an integer") from exc
        if value < 1:
            raise ValueError(f"{AUTO_EMBEDDING_LIMIT_ENV} must be positive")
        return min(value, MAX_AUTO_EMBEDDING_LIMIT)


    @staticmethod
    def auto_sync() -> bool:
        return os.environ.get(AUTO_EMBEDDING_SYNC_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


    @staticmethod
    def rerank_enabled() -> bool:
        return os.environ.get("SECOND_BRAIN_RERANK_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}


    @staticmethod
    def rerank_model() -> str:
        return os.environ.get("SECOND_BRAIN_RERANK_MODEL", DEFAULT_RERANK_MODEL).strip() or DEFAULT_RERANK_MODEL


    @staticmethod
    def rerank_fallback_model() -> str:
        return os.environ.get("SECOND_BRAIN_RERANK_FALLBACK_MODEL", DEFAULT_RERANK_FALLBACK_MODEL).strip() or DEFAULT_RERANK_FALLBACK_MODEL


    @staticmethod
    def rerank_candidate_limit() -> int:
        raw = os.environ.get("SECOND_BRAIN_RERANK_LIMIT", str(DEFAULT_RERANK_LIMIT)).strip()
        try:
            return max(2, min(int(raw), 20))
        except ValueError:
            return DEFAULT_RERANK_LIMIT


    @staticmethod
    def bounded_seconds(name: str, default: float) -> float:
        raw = os.environ.get(name, str(default)).strip()
        try:
            value = float(raw)
        except ValueError:
            return default
        if not math.isfinite(value):
            return default
        return max(
            0.25,
            min(value, BALANCED_HARD_DEADLINE_SECONDS),
        )


    @staticmethod
    def rerank_models(model=None, fallback_model=None) -> list[str]:
        models = []
        for value in ((model or ProviderPolicy.rerank_model)(),
                      (fallback_model or ProviderPolicy.rerank_fallback_model)()):
            if value and value not in models:
                models.append(value)
        return models

    @staticmethod
    def balanced_target_seconds(bounded=None) -> float:
        return (bounded or ProviderPolicy.bounded_seconds)(
            'SECOND_BRAIN_BALANCED_TARGET_SECONDS', DEFAULT_BALANCED_TARGET_SECONDS)

    @staticmethod
    def rerank_max_seconds(bounded=None) -> float:
        return (bounded or ProviderPolicy.bounded_seconds)(
            'SECOND_BRAIN_RERANK_MAX_SECONDS', DEFAULT_RERANK_STAGE_CAP_SECONDS)
