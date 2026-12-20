"""Embedding health combines local coverage, policy and durable queue state."""
from dataclasses import dataclass
import os
from typing import Any, Callable
from . import ops_status
from .embedding_lineage import EmbeddingLineage
from .vault_support import RETRIEVAL_DB_REL


@dataclass(frozen=True)
class EmbeddingHealthContext:
    provider_enabled: bool
    has_client: bool
    auto_mode: Callable[[], str]
    auto_limit: Callable[[], int]
    auto_sync: Callable[[], bool]
    coverage: Callable[[], dict]
    lineage: Callable[[], EmbeddingLineage]
    worker_status: Callable[[], dict]
    model: Callable[[], str]
    dimensions: Callable[[], int]
    queue_status: Callable[[], dict]


@dataclass(frozen=True)
class EmbeddingHealthService:
    context: EmbeddingHealthContext

    def status(self) -> dict[str, Any]:
        missing_config = []
        auto_mode = self.context.auto_mode()
        if auto_mode != "local" and not self.context.provider_enabled:
            missing_config.append("--enable-openai")
        if auto_mode != "local" and self.context.provider_enabled and not self.context.has_client and not os.environ.get("OPENAI_API_KEY"):
            missing_config.append("OPENAI_API_KEY")
        coverage = self.context.coverage()
        lineage = self.context.lineage()
        enqueue_enabled = auto_mode == "openai" and self.context.provider_enabled
        auto_reindex = ops_status.auto_reindex_status(
            auto_mode,
            openai_enabled=self.context.provider_enabled,
            limit=self.context.auto_limit(),
            worker_status=self.context.worker_status() if enqueue_enabled else None,
            sync_enabled=self.context.auto_sync(),
        )
        return {
            "openai_enabled": self.context.provider_enabled,
            "model": self.context.model(),
            "dimensions": self.context.dimensions(),
            "lineage": lineage.as_dict(),
            "cache_path": RETRIEVAL_DB_REL,
            "cache_entries": coverage["cache_entries"],
            "incompatible_cache_entries": coverage[
                "incompatible_cache_entries"
            ],
            "chunk_count": coverage["chunk_count"],
            "matching_embeddings": coverage["matching_embeddings"],
            "pending_embeddings": coverage["pending_embeddings"],
            "auto_reindex": auto_reindex,
            "embedding_queue": self.context.queue_status(),
            "missing_config": missing_config,
        }
