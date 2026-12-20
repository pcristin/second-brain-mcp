"""Stable identity for persisted embedding spaces."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


LEGACY_PROVIDER = "legacy"
LEGACY_SPACE_ID = "legacy-unknown"


@dataclass(frozen=True)
class EmbeddingLineage:
    provider: str
    space_id: str
    model: str
    dimensions: int

    def as_dict(self) -> dict[str, str | int]:
        return asdict(self)


def resolve_embedding_lineage(
    client: Any | None,
    model: str,
    dimensions: int,
) -> EmbeddingLineage:
    normalized_model = str(model).strip()
    safe_dimensions = int(dimensions)
    if client is None:
        provider = "openai"
        implementation = "http-v1"
    else:
        provider = _clean_identity(
            getattr(client, "embedding_provider", ""),
            fallback="custom",
        )
        explicit = getattr(client, "embedding_implementation", "")
        implementation = _clean_identity(
            explicit,
            fallback=f"{client.__class__.__module__}.{client.__class__.__qualname__}",
        )
    space_id = f"{provider}:{implementation}:{normalized_model}:{safe_dimensions}"
    return EmbeddingLineage(
        provider=provider,
        space_id=space_id,
        model=normalized_model,
        dimensions=safe_dimensions,
    )


def _clean_identity(value: Any, *, fallback: str) -> str:
    normalized = " ".join(str(value or "").split()).strip()
    return normalized or fallback
