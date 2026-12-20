"""Fresh, request-scoped metadata for recall candidates."""

from __future__ import annotations

from typing import Any

from .vault_refresh import active_recall_refresh


def recall_candidate_metadata(vault: Any, rel_path: str) -> dict[str, Any] | None:
    memo = active_recall_refresh(vault.root)
    if memo is not None:
        with memo.lock:
            if memo.page_hashes is not None and memo.page_texts is not None:
                with vault._wiki_source_read_lock() as current_generation:
                    if current_generation == memo.source_generation:
                        if rel_path not in memo.page_hashes:
                            return None
                        page_text = memo.page_texts.get(rel_path)
                        if page_text is not None:
                            return _metadata_from_text(vault, rel_path, page_text)
    with vault._wiki_source_read_lock():
        try:
            page_text = vault._safe_path(rel_path).read_text(
                encoding="utf-8",
                errors="replace",
            )
        except (OSError, ValueError):
            return None
        return _metadata_from_text(vault, rel_path, page_text)


def _metadata_from_text(vault: Any, rel_path: str, page_text: str) -> dict[str, Any] | None:
    try:
        metadata = vault._page_metadata(rel_path, text=page_text)
    except (OSError, ValueError):
        return None
    if str((vault._frontmatter(page_text) or {}).get("retracted_at") or "").strip():
        return None
    return metadata
