"""Additive request fields and validation shared by recall modes."""

from __future__ import annotations

from dataclasses import dataclass

from .taxonomy_filters import TaxonomyFilter
from .temporal_selection import normalize_temporal_timestamp


@dataclass(frozen=True)
class RecallRequest:
    query: str
    page_types: tuple[str, ...] = ()
    limit: int = 10
    include_recent: bool = True
    mode: str = "fast"
    include_semantic: bool = True
    include_derived_signals: bool = True
    refresh_index: bool = True
    scope: str | None = None
    as_of: str | None = None
    category: str | None = None
    tags: list[str] | None = None
    tag_match: str = "and"
    agent_view: str = ""
    project_id: str | None = None
    project_paths: frozenset[str] | None = None


def normalize_recall_request(request: RecallRequest, *, mode: str) -> RecallRequest:
    selected = TaxonomyFilter.parse(request.category, request.tags, request.tag_match)
    scope = request.scope
    if scope is not None:
        if not isinstance(scope, str) or (scope and scope != scope.strip()):
            raise ValueError("scope must be an exact string")
        if not scope:
            scope = None
    as_of = request.as_of
    if as_of is not None:
        if not isinstance(as_of, str):
            raise ValueError("as_of must be an ISO date or datetime")
        if not as_of.strip():
            as_of = None
        else:
            as_of = normalize_temporal_timestamp(as_of, field="as_of")
    return RecallRequest(
        query=str(request.query or "").strip(),
        page_types=tuple(request.page_types or ()),
        limit=max(1, min(int(request.limit), 50)),
        include_recent=bool(request.include_recent),
        mode=mode,
        include_semantic=bool(request.include_semantic),
        include_derived_signals=bool(request.include_derived_signals),
        refresh_index=bool(request.refresh_index),
        scope=scope,
        as_of=as_of, category=selected.category, tags=list(selected.tags), tag_match=selected.tag_match,
        agent_view=request.agent_view,
        project_id=request.project_id, project_paths=request.project_paths,
    )
