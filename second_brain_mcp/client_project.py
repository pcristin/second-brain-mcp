"""Defaults for discovery on a single owner-approved connection."""

from .personal_query import with_personal_context
from .project_catalog import (
    ApprovedProjectId, load_project_catalog, registered_scope_project, resolve_project_identity,
)


WIKI_TOOLS = frozenset({
    "recall_context", "answer_context", "search_wiki", "semantic_search_wiki",
    "hybrid_search_wiki", "list_recent",
})
PROJECT_INPUT = {
    "type": "string", "minLength": 1, "maxLength": 4096,
    "description": "Wiki pages by registered project name, alias, ID or path. Defaults to the approved "
                   "project if set. Explicit project filters exclude personal records and raw reports.",
}

# These records have exact textual scopes and no wiki membership metadata.
SCOPED_READS = frozenset({
    "list_records", "list_commitments", "periodic_review", "daily_briefing",
    "personal_agenda", "situation_overview", "inventory_status", "check_conditions", "troubleshoot",
})


def request_project(request):
    """Use the authenticated request, never clientInfo, headers or shared session state."""
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

    user = (getattr(request, "scope", None) or {}).get("user")
    if isinstance(user, AuthenticatedUser):
        return (user.access_token.claims or {}).get("project_id")
    return None


def apply_default(vault, name, arguments, project_id):
    if name in WIKI_TOOLS and "project" not in arguments:
        return {**arguments, "project": ApprovedProjectId(project_id)}
    if name in SCOPED_READS and not arguments.get("scope"):
        scope = _record_scope(vault, project_id)
        if not scope:
            raise ValueError("project must identify one registered project")
        return {**arguments, "scope": scope}
    return arguments


def _record_scope(vault, project_id):
    with vault._wiki_source_read_lock():
        catalog = load_project_catalog(vault.root)
        project = resolve_project_identity(project_id, catalog)["project"]
    if not project or project["project_id"] != project_id:
        raise ValueError("project must identify one registered project")
    scope = project["scope"] if project["scope"] not in ("", "global") else project["name"]
    owner = registered_scope_project(scope, catalog)
    return scope if owner and owner["project_id"] == project_id else None


def discovery_context(vault, arguments, result):
    """Keep personal lookups separate from wiki membership and explicit wiki-only filters."""
    if "project" not in arguments:
        return with_personal_context(vault, arguments, result)
    if not isinstance(arguments["project"], ApprovedProjectId):
        return result
    scope = _record_scope(vault, arguments["project"])
    if not scope or (arguments.get("scope") and arguments["scope"] != scope):
        return result
    return with_personal_context(vault, {**arguments, "scope": scope}, result)
