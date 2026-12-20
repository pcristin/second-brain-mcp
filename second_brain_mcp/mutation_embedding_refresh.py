"""Best-effort local and embedding refresh after a canonical mutation commits."""

from __future__ import annotations

import logging
from typing import Any


_LOGGER = logging.getLogger(__name__)


def refresh_after_committed_mutation(vault: Any) -> None:
    """Keep refresh failures from changing a mutation's committed outcome."""
    result = None
    try:
        result = vault._maybe_auto_reindex_embeddings()
    except Exception as exc:
        _LOGGER.warning(
            "Automatic embedding refresh after committed mutation raised %s",
            type(exc).__name__,
        )
    if isinstance(result, dict):
        if result.get("ok") is True and (result.get("queued") is True or result.get("sync") is True):
            return
        if result.get("ok") is False:
            _LOGGER.warning("Automatic embedding refresh after committed mutation failed")
    # The triage worker deliberately has no embedding-provider access. A skipped
    # or failed embedding hook leaves no refresh scheduled for its metadata.
    # Run outside the canonical transaction; the index service owns lock order.
    try:
        if vault._retrieval_db_path().exists() and not vault.index_management.ensure_fresh():
            _LOGGER.warning("Local index refresh after committed mutation failed")
    except Exception as exc:
        _LOGGER.warning(
            "Local index refresh after committed mutation raised %s",
            type(exc).__name__,
        )
