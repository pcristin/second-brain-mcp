"""Explicit project definitions derived from canonical Markdown, never inferred."""
from __future__ import annotations
from collections import OrderedDict
from copy import deepcopy
import base64
import hashlib
import json
from pathlib import Path
import uuid
from .entity_resolution import normalize_entity_key
from .frontmatter import parse_frontmatter
from .memory_operation_validation import validate_canonical_path
from .trust_policy import can_influence_default_recall, trust_zone_for_path, is_protected_memory


_CATALOGS=OrderedDict()

def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def string_list(value: str) -> list[str]:
    result = json.loads(value or '[]')
    if not isinstance(result, list) or any(not isinstance(x, str) or not x.strip() for x in result):
        raise ValueError('invalid_project_list')
    return result


def warm_catalog(root, read_snapshot):
    # Stage will scan again after the write. Its normal file-version, path and
    # owned-metadata checks revalidate observations from this read-side warmup.
    if root not in _CATALOGS:
        with read_snapshot():
            if root not in _CATALOGS:
                load_project_catalog(root)


def load_project_catalog(root: Path, *, snapshot=None) -> dict:
    root = Path(root).resolve()
    projects, warnings = [], []
    from .triage_snapshot import wiki_metadata
    snapshot=wiki_metadata(root) if snapshot is None else snapshot
    references=set()
    for record in snapshot.values():
        if record['metadata'].get('entity_kind')=='project_definition':
            try:references.update(string_list(record['metadata'].get('definition_paths_json','[]')))
            except ValueError:pass
    from .triage_store import TriageStore,DB_REL
    owned={}
    if references and (root/DB_REL).is_file():
        store=TriageStore(root)
        values=store.get_states(['owned_metadata:'+reference for reference in references])
        owned={reference:values.get('owned_metadata:'+reference,{}) for reference in references}
    version=(tuple((path,record['version']) for path,record in snapshot.items()),canonical_json(owned))
    cached=_CATALOGS.get(root)
    if cached and cached[0]==version:return deepcopy(cached[1])
    previously_checked = cached[2] if cached else {}
    checked = {}
    for relative,record in snapshot.items():
        try:
            meta = record['metadata']
            if meta.get('entity_kind') != 'project_definition':
                # wiki_metadata already reopened the directory chain without following
                # symlinks. Reuse only successful validation of this exact file version.
                if previously_checked.get(relative) != record['version']:
                    validate_canonical_path(root, relative)
                checked[relative] = record['version']
                continue
            validate_canonical_path(root, relative)
            if meta.get('privacy','personal') not in {'personal','public'} or is_protected_memory(relative,meta):
                warnings.append('private_project_definition'); continue
            if not can_influence_default_recall(trust_zone_for_path(relative,meta)):
                warnings.append('untrusted_project_definition'); continue
            pid=str(uuid.UUID(meta['project_id']))
            aliases=string_list(meta.get('aliases_json','[]'))
            references=string_list(meta.get('definition_paths_json','[]'))
            reference_hashes={}
            for reference in references:
                validate_canonical_path(root,reference)
                if owned.get(reference):
                    from .triage_evidence import input_fingerprint
                    reference_hashes[reference]=input_fingerprint((root/reference).read_bytes(),owned_metadata=owned[reference])
                else:reference_hashes[reference]=snapshot[reference]['sha256'] if reference in snapshot else sha256((root/reference).read_bytes())
            status=meta.get('status','active')
            if status not in {'active','paused','done','archived'}:
                raise ValueError('invalid_project_status')
            projects.append({'project_id':pid,'path':relative,'name':meta['title'],'aliases':aliases,
                'description':meta.get('description',''),'status':status,'scope':meta.get('scope',''),
                'definition_paths':references,'content_sha256':record['sha256'], '_reference_hashes':reference_hashes})
        except (ValueError,KeyError,OSError,UnicodeError):
            warnings.append('invalid_project_definition')
    projects.sort(key=lambda x:(x['project_id'],x['path']))
    for pid in {x['project_id'] for x in projects}:
        if sum(x['project_id']==pid for x in projects)>1:
            warnings.append('duplicate_project_id')
    keys={}
    for project in projects:
        for name in [project['name'],*project['aliases']]:
            keys.setdefault(normalize_entity_key(name),set()).add(project['project_id'])
    if any(len(v)>1 for v in keys.values()):
        warnings.append('ambiguous_project_alias')
    digest=sha256(canonical_json(projects).encode())
    for project in projects:
        project.pop('_reference_hashes')
    result={'projects':projects,'catalog_sha256':digest,'warnings':sorted(set(warnings))}
    _CATALOGS[root]=(version,deepcopy(result),checked);_CATALOGS.move_to_end(root)
    while len(_CATALOGS)>8:_CATALOGS.popitem(last=False)
    return result


def resolve_project_identity(identity: str, catalog: dict) -> dict:
    projects=catalog['projects']
    matches=[p for p in projects if identity in {p['project_id'],p['path']}]
    if not matches:
        key=normalize_entity_key(identity)
        matches=[p for p in projects if key in {normalize_entity_key(n) for n in [p['name'],*p['aliases']]}]
    if len(matches)==1:
        # Even a unique path cannot authorize a definition whose ID is duplicated.
        duplicates=[p for p in projects if p['project_id']==matches[0]['project_id']]
        if len(duplicates)>1:
            matches=duplicates
    return {'status':'found' if len(matches)==1 else 'ambiguous' if matches else 'missing',
        'project':matches[0] if len(matches)==1 else None,'candidates':matches if len(matches)!=1 else []}


def page_memberships(metadata: dict) -> list[dict]:
    try:
        value=json.loads(metadata.get('project_memberships_json','[]'))
        return [x for x in value if isinstance(x,dict) and isinstance(x.get('project_id'),str) and isinstance(x.get('citations'),list)] if isinstance(value,list) else []
    except (ValueError,TypeError):
        return []


def _registered_scope_project(scope, catalog):
    """A legacy scope must identify one project across aliases and exact scopes."""
    if not scope or scope == "global":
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


def registered_project_paths(project: dict, catalog: dict, documents: dict) -> frozenset[str]:
    """Resolve parent identity independently of local labels on each page."""
    pid = project.get("project_id")
    if not pid:
        return frozenset()
    legacy = {}
    paths = set()
    for path, record in documents.items():
        meta = record.get("metadata", {})
        ids = {p["project_id"] for p in page_memberships(meta)}
        if meta.get("project_id"):
            ids.add(meta["project_id"])
        if ids:
            if pid in ids:
                paths.add(path)
            continue
        scope = meta.get("scope", record.get("scope", ""))
        if scope not in legacy:
            owner = _registered_scope_project(scope, catalog)
            legacy[scope] = owner is not None and owner["project_id"] == pid
        if legacy[scope]:
            paths.add(path)
    return frozenset(paths)


def resolve_recall_project(root: Path, identity: str) -> tuple[str, frozenset[str]]:
    from .triage_snapshot import wiki_metadata

    if not isinstance(identity, str) or not identity.strip():
        raise ValueError("project must identify one registered project")
    snapshot = wiki_metadata(root)
    catalog = load_project_catalog(root, snapshot=snapshot)
    project = resolve_project_identity(identity, catalog)["project"]
    # A stored grant UUID must never start matching another project's alias.
    try:
        requested_id = str(uuid.UUID(identity))
    except ValueError:
        requested_id = None
    if not project or (requested_id and project["project_id"] != requested_id):
        raise ValueError("project must identify one registered project")
    return project["project_id"], registered_project_paths(project, catalog, snapshot)


def paginate_projects(catalog: dict, query: str, limit: int, cursor: str) -> dict:
    if not isinstance(query,str) or len(query)>200 or isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=100:
        raise ValueError('invalid_project_query')
    offset=0
    if cursor:
        try:
            token=json.loads(base64.urlsafe_b64decode(cursor).decode())
            if token['hash']!=catalog['catalog_sha256'] or token['query']!=query:
                raise ValueError('stale_project_cursor')
            offset=token['offset']
            if isinstance(offset,bool) or not isinstance(offset,int) or offset<0:
                raise ValueError('invalid_project_cursor')
        except (ValueError,KeyError,TypeError):
            raise ValueError('invalid_project_cursor') from None
    items=[p for p in catalog['projects'] if not query or normalize_entity_key(query) in normalize_entity_key(' '.join([p['name'],*p['aliases']]))]
    next_offset=offset+limit
    token=base64.urlsafe_b64encode(canonical_json({'hash':catalog['catalog_sha256'],'query':query,'offset':next_offset}).encode()).decode() if next_offset<len(items) else ''
    return {**catalog,'projects':items[offset:next_offset],'next_cursor':token}
