"""Scoped capture candidates from indexed claims and canonical page fallbacks."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from .capture_contexts import CaptureCandidateContext
from datetime import datetime, timezone
from .memory_capture import (
    extract_simple_claims, contradiction_candidates_from_pages,
    duplicate_search_query, duplicate_candidates_from_results,
)
from .retrieval import lifecycle_state


@dataclass(frozen=True)
class CaptureCandidateService:
    context: CaptureCandidateContext

    def contradiction_candidates(self, draft: dict[str, Any]) -> list[dict[str, str]]:
        draft_claims = extract_simple_claims(
            f"{draft['title']}. {draft['summary']} {draft['body']}"
        )
        if not draft_claims:
            return []
        draft_claims = [{**claim, "scope": draft.get("scope", "global")} for claim in draft_claims]
        sidecar = self.context.stored_conflicts(
            draft_claims,
            current_date=(
                datetime.now(timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            ),
        )
        if sidecar:
            return sidecar
        return contradiction_candidates_from_pages(draft, self.context.wiki_embedding_pages(), self.context.is_active)

    def duplicate_candidates(self, title: str, body: str, page_type: str) -> list[dict[str, str]]:
        query = duplicate_search_query(title, body)
        if not query:
            return []
        return duplicate_candidates_from_results(title, body, page_type, self.context.search_wiki(query), self.context.page_metadata)


def is_active_canonical_page(page: dict[str, Any]) -> bool:
    path = str(page.get("path", ""))
    if path in {"wiki/index.md", "wiki/log.md"} or path.endswith("/index.md"):
        return False
    if page.get("status") != "active":
        return False
    if page.get("superseded_by") or page.get("retracted_at"):
        return False
    return lifecycle_state(page)["current"]
