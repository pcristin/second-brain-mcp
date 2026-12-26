"""Defaults for discovery on a single owner-approved connection."""

from .project_catalog import load_project_catalog, resolve_project_identity


WIKI_TOOLS = frozenset({
    "recall_context", "answer_context", "search_wiki", "semantic_search_wiki",
    "hybrid_search_wiki", "list_recent",
})
PROJECT_INPUT = {
    "type": "string", "minLength": 1, "maxLength": 4096,
    "description": "Wiki pages by registered project name, alias, ID or path. Defaults to the approved "
                   "project if set. Excludes personal records and raw reports. Other filters narrow the result.",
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
    if name in WIKI_TOOLS:
        return {"project": project_id, **arguments}
    if name in SCOPED_READS and not arguments.get("scope"):
        with vault._wiki_source_read_lock():
            project = resolve_project_identity(project_id, load_project_catalog(vault.root))["project"]
        if not project or project["project_id"] != project_id:
            raise ValueError("project must identify one registered project")
        scope = project["scope"]
        return {**arguments, "scope": scope if scope not in ("", "global") else project["name"]}
    return arguments
