"""Deterministic, evidence-preserving storage migration; no provider calls."""
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid
from .backup_export import _directory, _fingerprint, _regular_file, _unchanged
from .frontmatter import parse_frontmatter,yaml_scalar
from .gardening_renderers import parse_page,replace_frontmatter
from .memory_operations import FileChange
from .project_catalog import page_memberships
from .trust_policy import can_influence_default_recall,trust_zone_for_path,is_protected_memory

def migration_settings(config):
    """Only use explicit local project names and aliases."""
    if not isinstance(config, dict) or set(config) - {"projects", "policy"}:
        raise ValueError("expected a project mapping and optional policy")
    projects = config.get("projects", {})
    if not isinstance(projects, dict):
        raise ValueError("projects must map names to lists of aliases")
    def valid(value):
        return isinstance(value, str) and bool(value.strip()) and value.isprintable()
    for name, aliases in projects.items():
        if not valid(name) or not isinstance(aliases, list) or not all(map(valid, aliases)):
            raise ValueError("invalid project or alias")
    return {name: list(dict.fromkeys([name, *projects[name]])) for name in sorted(projects)}


def effective_settings(config):
    """Snapshot exactly the settings used to produce the ordered changes."""
    settings = {"projects": migration_settings(config)}
    if "policy" not in config:
        return settings
    policy = config["policy"]
    keys = {"path", "predecessors", "title", "scope", "effective", "body"}
    if not isinstance(policy, dict) or set(policy) != keys:
        raise ValueError("invalid replacement policy configuration")
    if not all(isinstance(policy[k], str) and policy[k].strip() for k in keys - {"predecessors"}):
        raise ValueError("policy fields must be nonempty strings")
    target = policy["path"]
    predecessors = policy["predecessors"]
    if not isinstance(predecessors, list) or not predecessors:
        raise ValueError("expected predecessor paths")
    paths = [target, *predecessors]
    if any(not isinstance(p, str) or not re.fullmatch(r"wiki/decisions/[\w.-]+\.md", p)
           for p in paths) or len(set(paths)) != len(paths):
        raise ValueError("expected distinct decision paths")
    settings["policy"] = dict(policy, predecessors=list(predecessors),
                              effective=date.fromisoformat(policy["effective"]).isoformat())
    return settings


def append_block(original, block):
    """Append a generated LF block using the page's newline, preserving its full prefix."""
    newline = "\r\n" if original.partition("\n")[0].endswith("\r") else "\n"
    if not original or original.endswith(newline * 2):
        gap = ""
    else:
        gap = newline if original.endswith(newline) else newline * 2
    return original + gap + block.replace("\n", newline)


def plan_policy(policy, pages, metadata, changes):
    """Optionally link a supplied replacement decision to its predecessors."""
    target, predecessors, effective = policy["path"], policy["predecessors"], policy["effective"]
    if target in pages:
        if all(metadata.get(p, {}).get("superseded_by") == target for p in predecessors):
            return
        raise ValueError("policy target already exists")
    if any(p not in pages or not eligible(p, metadata[p]) or metadata[p].get("superseded_by")
           for p in predecessors):
        raise ValueError("predecessors must be present and eligible for replacement")
    fields = {"title": policy["title"], "type": "decision", "status": "active",
              "privacy": "personal", "trust_zone": "canonical", "scope": policy["scope"],
              "valid_from": effective, "supersedes": json.dumps(predecessors),
              "storage_managed": "current-policy-v1"}
    links = "".join(f"- [[{path}]]\n" for path in predecessors)
    body = f'# {policy["title"]}\n\n{policy["body"]}\n\n## Earlier decisions\n\n{links}'
    changes[target] = FileChange(target, None, page(fields, body).encode())
    for path in predecessors:
        original = changes[path].after.decode() if path in changes else pages[path]
        updated = replace_frontmatter(original, {"superseded_by": target, "valid_until": effective})
        changes[path] = FileChange(path, digest(pages[path].encode()), updated.encode())
    index = "wiki/index.md"
    if index in pages:
        original = changes[index].after.decode() if index in changes else pages[index]
        updated = append_block(original, f"- [[{target}|Current policy]]\n")
        changes[index] = FileChange(index, digest(pages[index].encode()), updated.encode())


def digest(data):return hashlib.sha256(data).hexdigest()


def page(fields,body):
    return '---\n'+'\n'.join(k+': '+yaml_scalar(v) for k,v in fields.items())+'\n---\n'+body


def eligible(path,meta):
    return (meta.get('privacy','personal') in {'personal','public'} and
        not is_protected_memory(path,meta) and can_influence_default_recall(trust_zone_for_path(path,meta)))


def explicit_projects(meta, projects):
    text=meta.get('title','')+'\n'+meta.get('scope','')
    return [name for name,aliases in projects.items() if any(
        re.search(r'(?<![\w])'+re.escape(alias)+r'(?![\w])',text,re.I) for alias in aliases)]


def split_catalog(path,text):
    parsed=parse_page(text)
    if not parsed or parsed[0].get('storage_catalog_split') or len(text.encode())<=12000:return []
    meta,front,body=parsed
    # Fixed UTF-8 byte bound; prefer complete lines, support long Unicode lines.
    chunks=[];current=''
    for char in body:
        if len((current+char).encode())>7500:
            boundary=current.rfind('\n')+1
            if boundary:
                chunks.append(current[:boundary]);current=current[boundary:]
            else:chunks.append(current);current=''
        current+=char
    if current:chunks.append(current)
    changes=[];links=[]
    for i,chunk in enumerate(chunks,1):
        rel=path.removesuffix('.md')+f'-part-{i:02d}.md'
        fields={'title':meta.get('title','Catalog')+f' — part {i}',
            'lineage_parent':path,'storage_catalog_split':'part',
            'original_body_sha256':digest(body.encode())}
        rendered=replace_frontmatter(front,fields)+chunk
        if len(rendered.encode())>10000:raise ValueError('catalog metadata exceeds bounded evidence size')
        changes.append(FileChange(rel,None,rendered.encode()))
        links.append(f'- [[{rel}|Part {i}]]')
    rendered=replace_frontmatter(front,{'storage_catalog_split':'index','original_body_sha256':digest(body.encode())})
    rendered = append_block(rendered, '# '+meta.get('title','Catalog')+'\n\nHistorical evidence catalog, split without changing its contents. Parts in order reproduce the original body exactly. These are historical references, not current issue status.\n\n'+'\n'.join(links)+'\n')
    changes.append(FileChange(path,digest(text.encode()),rendered.encode()))
    return changes


def migration_path(path):
    """Normalize parent components only after checking the path they cancel."""
    path = Path(path).absolute()
    result = Path(path.anchor)
    for part in path.parts[1:]:
        if part == "..":
            # Lexically removing link/.. can silently redirect the migration.
            with _directory(result, search_only=True):
                result = result.parent
        else:
            result /= part
    return result


def storage_pages(root):
    """Fail closed on incomplete walks. Preserve exact UTF-8 bytes, including CRLF."""
    def fail(error):
        raise error

    pages = {}
    with _directory(migration_path(root) / "wiki") as wiki:
        for folder, dirs, files, fd in os.fwalk(".", dir_fd=wiki, onerror=fail):
            for name in dirs:
                if not stat.S_ISDIR(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                    raise ValueError("unsafe wiki directory")
            for name in files:
                if name.endswith(".md"):
                    with _regular_file(fd, name) as handle:
                        version = _fingerprint(os.fstat(handle.fileno()))
                        pages[(Path("wiki") / folder / name).as_posix()] = handle.read().decode("utf-8")
                        _unchanged(handle, fd, name, version)
    return dict(sorted(pages.items()))


def plan_storage(root, *, config=None):
    settings = effective_settings({} if config is None else config)
    return plan_pages(storage_pages(root), settings)


def plan_pages(pages, config):
    projects = config["projects"]
    metadata={p:(parse_frontmatter(t) or {}) for p,t in pages.items()}
    changes={};groups={name:[] for name in projects};ambiguous=[]
    for path,meta in metadata.items():
        if meta.get('storage_managed') or meta.get('entity_kind')=='project_definition' or not eligible(path,meta):continue
        names=explicit_projects(meta, projects)
        if len(names)==1:groups[names[0]].append(path)
        elif len(names)>1:ambiguous.append(path)
    definitions={m.get('title'): (p,m) for p,m in metadata.items() if m.get('entity_kind')=='project_definition'}
    for name,paths in groups.items():
        if not paths:continue
        if name in definitions:definition,dm=definitions[name];pid=dm['project_id']
        else:
            pid=str(uuid.uuid5(uuid.NAMESPACE_URL,'urn:secondbrain:storage-project:'+name))
            definition='wiki/projects/project-'+pid+'.md'
            fields={'title':name,'type':'project','entity_kind':'project_definition','project_id':pid,
                'aliases_json':json.dumps([a for a in projects[name] if a!=name]),
                'definition_paths_json':json.dumps(paths[:3]),'scope':name,'status':'active',
                'privacy':'personal','trust_zone':'canonical','storage_managed':'project-definition-v1'}
            content=page(fields,'# '+name+'\n\nStable identity drawn from explicit project names in retained evidence. “Active” denotes the catalog entry, not a claim about current delivery status.\n')
            changes[definition]=FileChange(definition,None,content.encode())
        for path in paths:
            meta=metadata[path];members=page_memberships(meta)
            if any(m['project_id']==pid for m in members):continue
            # Preserve domain/task scope; project membership is an orthogonal field.
            original=pages[path];claim={'title':meta.get('title',''),'scope':meta.get('scope','')}
            citation={'path':path,'content_sha256':digest(original.encode()),'role':'explicit_project_identity',
                'excerpt':json.dumps(claim,ensure_ascii=False),'evidence_version':'pre_migration_operation_history'}
            members.append({'project_id':pid,'citations':[citation],'decision_id':'storage-explicit-identity-v1'})
            updated=replace_frontmatter(original,{'project_memberships_json':json.dumps(members,ensure_ascii=False,sort_keys=True),
                'storage_original_scope':meta.get('scope',''),'storage_membership_basis':'explicit title/scope; owner-authorized migration'})
            changes[path]=FileChange(path,digest(original.encode()),updated.encode())
        hub=f'wiki/projects/state-{pid}.md'
        if hub not in pages:
            latest=sorted(paths,key=lambda p:(metadata[p].get('updated',metadata[p].get('created','')),p),reverse=True)[:12]
            body=f'# {name}: evidence and current-state navigation\n\nProject: [[{definition}|{name}]]\n\nThese links locate retained observations. Recency alone does not establish current truth; check validity, supersession and live state before acting. Conflicts are not resolved by this migration.\n\n## Recent evidence\n\n'
            body+='\n'.join(f'- [[{p}|{metadata[p].get("title",Path(p).stem)}]]' for p in latest)+'\n'
            changes[hub]=FileChange(hub,None,page({'title':name+' evidence hub','type':'overview','privacy':'personal','status':'active','trust_zone':'canonical','storage_managed':'project-hub-v1'},body).encode())
    for path,text in pages.items():
        if 'migrated-memory-catalog' in path:
            composed=changes[path].after.decode() if path in changes else text
            for change in split_catalog(path,composed):
                if change.path==path:change=FileChange(path,digest(text.encode()),change.after)
                if change.path in pages and change.expected_sha256 is None:raise ValueError('catalog part already exists')
                changes[change.path]=change
    # Bounded monthly journal navigation, preserving every existing journal path.
    months={}
    for path,meta in metadata.items():
        if meta.get('type')=='log' and eligible(path,meta):months.setdefault(Path(path).name[:7],[]).append(path)
    navigation=[]
    for month,paths in sorted(months.items()):
        if not re.fullmatch(r'\d{4}-\d{2}',month):continue
        rel=f'wiki/journal/{month}-index.md';navigation.append((rel,month))
        if rel not in pages:
            body='# Journal '+month+'\n\nHistorical activity, separate from current decisions.\n\n'+'\n'.join(f'- [[{p}|{metadata[p].get("title",Path(p).stem)}]]' for p in paths)+'\n'
            changes[rel]=FileChange(rel,None,page({'title':'Journal '+month,'type':'overview','privacy':'personal','storage_managed':'journal-index-v1'},body).encode())
    if navigation and 'wiki/journal/index.md' not in pages:
        body='# Journal Index\n\n'+'\n'.join(f'- [[{p}|{label}]]' for p,label in navigation)+'\n'
        changes['wiki/journal/index.md']=FileChange('wiki/journal/index.md',None,page({'title':'Journal Index','type':'overview','privacy':'personal','storage_managed':'journal-index-v1'},body).encode())
    index='wiki/index.md'
    if index in pages and '## Storage navigation' not in pages[index]:
        destinations=[(p,'Project evidence hub') for p in sorted({*pages,*changes}) if p.startswith('wiki/projects/state-')]
        if navigation:destinations.append(('wiki/journal/index.md','Historical journals'))
        if destinations:
            block = '## Storage navigation\n\n'+'\n'.join(f'- [[{p}|{label}]]' for p,label in destinations)+'\n'
            body = append_block(pages[index], block)
            changes[index]=FileChange(index,digest(pages[index].encode()),body.encode())
    if "policy" in config:
        plan_policy(config["policy"], pages, metadata, changes)
    return list(changes.values()),{'project_memberships':sum('storage_original_scope' in c.after.decode() for c in changes.values()),
        'projects':{k:len(v) for k,v in groups.items() if v},'ambiguous_unchanged':ambiguous,'changed_files':len(changes)}
