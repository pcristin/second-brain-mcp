"""Compatibility consolidation using guarded, recoverable canonical operations."""
from datetime import datetime, timezone
import hashlib

from .consolidation_guard import check_proposal
from .frontmatter import parse_frontmatter, strip_frontmatter, yaml_scalar
from .gardening_renderers import canonical_json, render_consolidation_source
from .vault_support import PAGE_TYPES, PRIVACY_LEVELS, CONFIDENCE_LEVELS
from .memory_operation_journal import read_manifest
from .memory_operation_validation import PreflightConflict, validate_canonical_path, validate_page_content
from .memory_operations import FileChange, apply_operation
from .mutation_embedding_refresh import refresh_after_committed_mutation
from .trust_policy import can_influence_default_recall, trust_zone_for_path, PROTECTED_TYPES


def consolidate(vault, source_paths, *, title, page_type='concept', content='',
                privacy='personal', confidence='medium', operation_id=''):
    vault._require_write()
    paths=list(dict.fromkeys(source_paths))
    if not 2 <= len(paths) <= 6:
        raise ValueError('consolidation requires between two and six source memories')
    title=vault._clean_title(title)
    for value,allowed,name in ((page_type,PAGE_TYPES,'page_type'),(privacy,PRIVACY_LEVELS,'privacy'),
                               (confidence,CONFIDENCE_LEVELS,'confidence')):
        vault._validate_enum(value,allowed,name)
    if page_type in PROTECTED_TYPES:raise ValueError("protected target types cannot be consolidated")
    if content.strip():content=vault._clean_content(content)
    request={'paths':paths,'title':title,'type':page_type,'content':content,'privacy':privacy,'confidence':confidence}
    digest=hashlib.sha256(canonical_json(request).encode()).hexdigest()
    operation_id=operation_id or 'consolidate-'+digest[:40]
    metadata={'reason':'consolidate retained sources','request_sha256':digest}
    from .memory_operation_validation import validate_operation_id
    validate_operation_id(operation_id)
    target=f'wiki/{PAGE_TYPES[page_type]}/consolidated-{digest[:20]}.md'
    manifest=read_manifest(vault.root,operation_id)
    if manifest:
        # The engine checks exact request metadata and post-state before replay.
        result=apply_operation(vault.root,operation_id=operation_id,kind='gardening',changes=[],
                               metadata=metadata,change_factory=lambda: [],save_event_vault=vault)
        return _response(vault,result,target,paths)
    before={}
    with vault._wiki_source_read_lock():
        for path in paths:
            validate_canonical_path(vault.root,path)
            raw=(vault.root/path).read_bytes()
            validate_page_content(path,raw)
            meta=parse_frontmatter(raw.decode()) or {}
            if not can_influence_default_recall(trust_zone_for_path(path,meta)):
                raise ValueError('consolidation sources must be canonical or reviewed')
            before[path]=raw
    if not content.strip():
        content='\n\n'.join(f'## Source: {path}\n\n{strip_frontmatter(raw.decode()).strip()}'
                             for path,raw in before.items())
    # No truncation: the provider guard rejects evidence exceeding its boundary.
    content=vault._clean_content(content)
    day=datetime.now(timezone.utc).date().isoformat()
    scopes={(parse_frontmatter(raw.decode()) or {}).get('scope','') for raw in before.values()}
    if len(scopes)>1:raise ValueError('consolidation sources must have the same scope')
    lineage=canonical_json([{'path':p,'content_sha256':hashlib.sha256(raw).hexdigest()} for p,raw in before.items()])
    fields={'title':title,'type':page_type,'status':'active','privacy':privacy,'confidence':confidence,
            'created':day,'updated':day,'trust_zone':'canonical','scope':next(iter(scopes)),
            'source_lineage_json':lineage}
    rendered='---\n'+''.join(f'{key}: {yaml_scalar(value)}\n' for key,value in fields.items())+'---\n\n'+f'# {title}\n\n{content}\n'
    after={p:render_consolidation_source(raw.decode(),target) for p,raw in before.items()}
    after[target]=rendered
    hashes={p:hashlib.sha256(raw).hexdigest() for p,raw in before.items()}
    hashes[target]=None
    conflict=check_proposal(vault,{'kind':'consolidate','expected_hashes':hashes,'after':after})
    def changes():
        if conflict:raise PreflightConflict(target,conflict)
        return [FileChange(p,hashes[p],text.encode()) for p,text in after.items()]
    result=apply_operation(vault.root,operation_id=operation_id,kind='gardening',changes=[],
                           metadata=metadata,change_factory=changes,save_event_vault=vault)
    return _response(vault,result,target,paths)


def _response(vault,result,target,paths):
    applied=result['outcome'] in {'applied','already_applied'}
    if applied:refresh_after_committed_mutation(vault)
    return {**result,'path':target,'target_path':target,'sources_marked':len(paths) if applied else 0,
            'undo_id':result['operation_id']+'-undo' if applied and len(result['operation_id'])<=59 else ''}
