"""Deterministic project identity, evidence, and citation helpers."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from .temporal_selection import (
    TRUSTED_SUPERSESSION_ZONES,
    expand_temporal_chain,
    frontmatter_path_list,
    normalize_temporal_timestamp,
    parse_temporal_timestamp,
)


_WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^|\]]*)?(?:\|[^\]]*)?\]\]")


def normalize_briefing_request(
    project: str,
    since: str,
    as_of: str,
    limit: int,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not isinstance(project, str) or not project or project != project.strip():
        raise ValueError("project must be a non-empty exact string")
    if not isinstance(since, str) or (since and since != since.strip()):
        raise ValueError("since must be an exact ISO date or datetime")
    if not isinstance(as_of, str) or (as_of and as_of != as_of.strip()):
        raise ValueError("as_of must be an exact ISO date or datetime")
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError("limit must be an integer")
    resolved_as_of = normalize_temporal_timestamp(
        as_of or (now or datetime.now().astimezone()).isoformat(),
        field="as_of",
    )
    resolved_since = normalize_temporal_timestamp(since, field="since") if since else ""
    if resolved_since:
        since_instant = parse_temporal_timestamp(resolved_since, field="since")
        as_of_instant = parse_temporal_timestamp(resolved_as_of, field="as_of")
        if since_instant and as_of_instant and since_instant > as_of_instant:
            raise ValueError("since must be at or before as_of")
    return {
        "project": project,
        "since": resolved_since,
        "as_of": resolved_as_of,
        "comparison_period": "explicit" if resolved_since else "unspecified",
        "limit": max(1, min(limit, 100)),
    }


def project_choices(projects: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [
        {
            "path": str(item.get("path", "")),
            "title": str(item.get("title", "")),
            "scope": str(item.get("scope", "")),
        }
        for item in sorted(projects, key=lambda item: str(item.get("path", "")))
    ]


def resolve_project(
    project: str,
    definitions: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, list[dict[str, str]], str]:
    by_path = {str(item["path"]): item for item in definitions}
    if project in by_path:
        return by_path[project], [], "path"
    scope_matches = [item for item in definitions if item.get("scope") == project]
    if len(scope_matches) == 1:
        return scope_matches[0], [], "scope"
    if len(scope_matches) > 1:
        return None, project_choices(scope_matches), "ambiguous_project"
    normalized = project.casefold()
    title_matches = [
        item
        for item in definitions
        if normalized in {
            str(item.get("title", "")).casefold(),
            PurePosixPath(str(item.get("path", ""))).stem.casefold(),
        }
    ]
    warning = "ambiguous_project" if len(title_matches) > 1 else "missing_project"
    return None, project_choices(title_matches), warning


def explicit_wiki_links(text: str) -> set[str]:
    targets = set()
    for match in _WIKILINK.finditer(text):
        target = match.group(1).strip()
        pure = PurePosixPath(target)
        if (
            pure.as_posix() == target
            and pure.parts[:1] == ("wiki",)
            and len(pure.parts) > 1
            and pure.suffix == ".md"
            and all(part not in {"", ".", ".."} for part in pure.parts)
        ):
            targets.add(target)
    return targets


def project_scope_is_unique(selected, definitions):
    scope = str(selected.get('scope', ''))
    if selected.get('metadata', {}).get('entity_kind') == 'project_definition':
        definitions = [item for item in definitions
                       if item.get('metadata', {}).get('entity_kind') == 'project_definition']
    return bool(scope) and sum(item.get('scope') == scope for item in definitions) == 1


def _registered_scope_project(scope, catalog):
    """A legacy scope must identify one project across aliases and exact scopes."""
    from .project_catalog import resolve_project_identity
    if not scope:
        return None
    resolution = resolve_project_identity(scope, catalog)
    candidates = ([resolution['project']] if resolution['project'] else resolution['candidates'])
    candidates = {item['path']: item for item in candidates}
    candidates.update((item['path'], item) for item in catalog['projects'] if item.get('scope') == scope)
    if len(candidates) != 1:
        return None
    project = next(iter(candidates.values()))
    if sum(item['project_id'] == project['project_id'] for item in catalog['projects']) != 1:
        return None
    return project


def briefing_document_paths(
    selected: dict[str, Any],
    definitions: list[dict[str, Any]],
    documents: list[dict[str, Any]],
    *,
    catalog: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    path = str(selected["path"])
    scope = str(selected.get("scope", ""))
    warnings: list[str] = []
    scope_is_unique = project_scope_is_unique(selected, definitions)
    if scope and not scope_is_unique:
        warnings.append("ambiguous_scope")
    if not scope:
        warnings.append("missing_scope")

    by_path = {str(item["path"]): item for item in documents}
    linked = explicit_wiki_links(str(selected.get("text", "")))
    include_paths = {path}
    metadata = selected.get('metadata', {})
    registered = metadata.get('entity_kind') == 'project_definition'
    if registered:
        import json
        from .project_catalog import page_memberships
        pid = metadata.get('project_id', '')
        try:
            include_paths.update(p for p in json.loads(metadata.get('definition_paths_json', '[]')) if p in by_path)
        except (ValueError, TypeError):
            warnings.append('invalid_project_references')
        include_paths.update(str(d['path']) for d in documents if any(m['project_id'] == pid for m in page_memberships(d.get('metadata', {}))))
    include_paths.update(target for target in linked if target in by_path)
    if registered and catalog is not None:
        for item in documents:
            # Canonical membership overrides legacy scope inference. Explicit links
            # and definition references above remain independent evidence edges.
            if page_memberships(item.get('metadata', {})):
                continue
            owner = _registered_scope_project(str(item.get('scope', '')), catalog)
            if owner and owner['project_id'] == pid:
                include_paths.add(str(item['path']))
    elif scope_is_unique:
        include_paths.update(
            str(item["path"])
            for item in documents
            if str(item.get("scope", "")) == scope
        )
    if scope and not scope_is_unique:
        # An exact project path resolves identity but does not authorize every
        # page in a shared scope. Follow only explicit trusted temporal edges
        # from the project and evidence it directly links.
        def eligible(document: dict[str, Any]) -> bool:
            return (
                str(document.get("scope", "")) == scope
                and str(document.get("trust_zone", "")).casefold()
                in TRUSTED_SUPERSESSION_ZONES
            )

        def temporal_candidate(document: dict[str, Any]) -> dict[str, Any]:
            text = str(document.get("text", ""))
            return {
                "path": str(document["path"]),
                "scope": str(document.get("scope", "")),
                "trust_zone": str(document.get("trust_zone", "")),
                "supersedes": frontmatter_path_list(text, "supersedes"),
                "superseded_by": frontmatter_path_list(text, "superseded_by"),
            }

        roots = [
            temporal_candidate(by_path[item])
            for item in sorted(include_paths)
            if item in by_path and eligible(by_path[item])
        ]

        def load_candidate(target: str) -> dict[str, Any] | None:
            document = by_path.get(target)
            if document is None or not eligible(document):
                return None
            return temporal_candidate(document)

        expanded, chain_warnings = expand_temporal_chain(roots, load_candidate)
        include_paths.update(str(item["path"]) for item in expanded)
        warnings.extend(chain_warnings)
    return [by_path[item] for item in sorted(include_paths) if item in by_path], warnings


def empty_result(
    request: dict[str, Any],
    *,
    warnings: list[str],
    coverage: dict[str, Any],
    candidates: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    result = {
        "project": None,
        "as_of": request["as_of"],
        "since": request["since"],
        "comparison_period": request["comparison_period"],
        "current_decisions": [],
        "changes": [],
        "open_questions": [],
        "next_actions": [],
        "conflicts": [],
        "citations": [],
        "coverage": coverage,
        "warnings": list(dict.fromkeys(warnings)),
    }
    if candidates:
        result["candidates"] = candidates
    return result
