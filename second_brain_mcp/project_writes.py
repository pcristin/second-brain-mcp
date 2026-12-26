"""Write policy for a single authenticated, project-bound MCP invocation.

The executor sets a binding per request. Nested writers use it inside their
existing source locks, including commits that follow a separate read phase.
No tool argument, vault property or shared client registration sets authority.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json
from pathlib import Path

from .frontmatter import parse_frontmatter
from .memory_operation_validation import validate_canonical_path
from .project_catalog import (
    canonical_json, load_project_catalog, registered_scope_project, resolve_project_identity,
)

# Opt in only handlers with a bounded write set. New write tools are denied
# until they enforce this constraint themselves.
SUPPORTED = frozenset({
    "save_memory", "capture_memory", "ingest_source", "update_memory",
    "retract_memory", "restore_memory", "forget_memory", "manage_task", "manage_record",
})
STRUCTURED = frozenset({"manage_task", "manage_record"})


class ProjectWriteDenied(PermissionError):
    pass


def available(handler):
    return not handler.requires_write or handler.name in SUPPORTED


def membership_json(project_id):
    # A direct assignment has no classifier evidence or inferred citations.
    return canonical_json([{"project_id": project_id, "citations": []}])


def _unique_object(items):
    value = dict(items)
    if len(value) != len(items):
        raise ProjectWriteDenied
    return value


def _metadata(root, path):
    try:
        page = root / validate_canonical_path(root, path)
        if not page.is_file() or page.stat().st_nlink != 1:
            raise ProjectWriteDenied
        text = page.read_text(encoding="utf-8")
    except (OSError, ValueError):
        raise ProjectWriteDenied from None
    # Lists of source URIs can add non-field keys to the permissive reader.
    # Insist that both readers agree on the ownership fields.
    strict = parse_frontmatter(text, strict=True)
    effective = parse_frontmatter(text) or {}
    keys = ("project_id", "project_memberships_json", "entity_kind", "scope")
    if not strict or any(strict.get(key) != effective.get(key) for key in keys):
        raise ProjectWriteDenied
    return strict


def _require_owner(path, metadata, project_id, catalog):
    if (metadata.get("entity_kind") == "project_definition"
            or path == "wiki/log.md" or path.endswith("/index.md")):
        raise ProjectWriteDenied
    if metadata.get("project_id", project_id) != project_id:
        raise ProjectWriteDenied
    if "project_memberships_json" in metadata:
        # Reads accept any matching membership. Edits require exclusive
        # ownership and must never downgrade malformed links to a scope match.
        try:
            members = json.loads(metadata["project_memberships_json"],
                                 object_pairs_hook=_unique_object)
        except ValueError:
            raise ProjectWriteDenied from None
        if not isinstance(members, list) or not members:
            raise ProjectWriteDenied
        if any(
            not isinstance(item, dict) or item.get("project_id") != project_id
            or not isinstance(item.get("citations"), list) for item in members
        ):
            raise ProjectWriteDenied
        return
    owner = registered_scope_project(metadata.get("scope"), catalog)
    if not owner or owner["project_id"] != project_id:
        raise ProjectWriteDenied


def _project(root, project_id):
    catalog = load_project_catalog(root)
    project = resolve_project_identity(project_id, catalog)["project"]
    if not project or project["project_id"] != project_id:
        raise ProjectWriteDenied
    return project, catalog


def _primary_scope(project):
    return project["scope"] if project["scope"] not in ("", "global") else project["name"]


@dataclass(frozen=True)
class Binding:
    project_id: str
    scope: str
    paths: tuple[str, ...]
    structured: bool

    def validate(self, root, project, catalog):
        # Local labels can be more specific than a project's registered scope.
        # Do not accept another registered project as a destination.
        if self.structured:
            owner = registered_scope_project(self.scope, catalog)
            if not owner or owner["project_id"] != self.project_id or _primary_scope(project) != self.scope:
                raise ProjectWriteDenied
        elif self.scope not in ("", "global", _primary_scope(project)):
            resolution = resolve_project_identity(self.scope, catalog)
            matches = resolution["candidates"] or ([resolution["project"]] if resolution["project"] else [])
            if any(p["project_id"] != self.project_id for p in matches) or any(
                p["scope"] == self.scope and p["project_id"] != self.project_id for p in catalog["projects"]
            ):
                raise ProjectWriteDenied
        for path in self.paths:
            _require_owner(path, _metadata(root, path), self.project_id, catalog)


_CURRENT: ContextVar[Binding | None] = ContextVar("project_write", default=None)


def current():
    return _CURRENT.get()


def check_locked(root: Path):
    """Recheck the parent and every existing target under the writer's lock."""
    binding = current()
    if binding:
        binding.validate(root, *_project(root, binding.project_id))
    return binding


def check_stored_scope(scope):
    """Check standalone rows under the same lock as the project and the receipt."""
    binding = current()
    if binding and binding.structured and scope != binding.scope:
        raise ProjectWriteDenied


def check_linked_record(root, scope, kind):
    """An explicit task link can follow the label of its verified parent page."""
    binding = current()
    if not binding:
        return
    project, catalog = _project(root, binding.project_id)
    attached = kind == "task" and not binding.structured and len(binding.paths) == 1
    if attached and scope != _primary_scope(project):
        path = binding.paths[0]
        metadata = _metadata(root, path)
        if not scope or scope.casefold() == "global" or metadata.get("scope") != scope:
            raise ProjectWriteDenied
        # Only the linked revision can inherit a local label. Check both the
        # page's exclusive membership and conflicting registered destinations.
        _require_owner(path, metadata, binding.project_id, catalog)
        record = Binding(binding.project_id, scope, (), False)
    else:
        record = Binding(binding.project_id, scope, (), True)
    record.validate(root, project, catalog)


def _bind(vault, name, arguments, project_id):
    project, catalog = _project(vault.root, project_id)
    primary = _primary_scope(project)
    paths = ()
    scope = ""
    structured = name in STRUCTURED
    if name == "manage_task" and arguments.get("read_page"):
        paths = (arguments["read_page"]["path"],)
        structured = False  # Attached tasks follow the validated page.
    elif structured:
        scope = arguments.get("scope", primary)
        # Creates need a destination. Keep transitions byte-for-byte compatible
        # with old operation receipts and check the stored target in the writer.
        if arguments.get("action") == "create":
            arguments = {**arguments, "scope": scope}
        if arguments.get("correction_source"):
            paths = (arguments["correction_source"]["path"],)
    elif name in {"save_memory", "capture_memory"}:
        scope = arguments.get("scope", "").strip()
        if not scope or scope == "global":
            scope = primary
        arguments = {**arguments, "scope": scope}
    elif name in {"ingest_source", "draft_concepts_from_source", "list_reviews"}:
        scope = primary
    elif name == "update_memory":
        paths = tuple(arguments["previous_paths"])
        scope = arguments["scope"].strip()
    elif name in {"retract_memory", "restore_memory", "forget_memory"}:
        paths = (arguments["path"],)
    else:
        raise ProjectWriteDenied
    binding = Binding(project_id, scope, paths, structured)
    binding.validate(vault.root, project, catalog)
    return binding, arguments


@contextmanager
def authorize(vault, handler, arguments, project_id):
    binding = None
    if project_id:
        if not available(handler):
            raise ProjectWriteDenied
        draft_write = handler.name == "draft_concepts_from_source" and arguments.get("route", "draft_only") != "draft_only"
        if handler.requires_write or draft_write or handler.name == "list_reviews":
            with vault._wiki_source_read_lock():
                binding, arguments = _bind(vault, handler.name, arguments, project_id)
    with _activate(binding):
        yield arguments


@contextmanager
def for_promotion(root, project_id, scope):
    """Restore a review's parent while the owner holds the canonical lock."""
    if not project_id:
        yield
        return
    project, catalog = _project(root, project_id)
    if not scope or scope == "global":
        scope = _primary_scope(project)
    binding = Binding(project_id, scope, (), False)
    binding.validate(root, project, catalog)
    with _activate(binding):
        yield


@contextmanager
def _activate(binding):
    token = _CURRENT.set(binding)
    try:
        yield
    finally:
        _CURRENT.reset(token)
