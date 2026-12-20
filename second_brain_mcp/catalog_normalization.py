"""Version/hash-bound legacy wiki label migration through reversible operations."""
from __future__ import annotations
from collections import Counter
from contextlib import closing
import sqlite3
import json
from pathlib import Path

from .catalog_actual_evaluation import encoded, sha
from .frontmatter import _frontmatter_parts, parse_frontmatter, yaml_scalar
from .memory_operations import FileChange, apply_operation, _existing_operation_result
from .memory_operation_validation import prepare_changes, PreflightConflict
from .memory_operation_git import staged_paths
from .memory_operation_journal import read_manifest, read_history_bytes
from .memory_taxonomy import TAXONOMY_VERSION, taxonomy_metadata
from .taxonomy_catalog import CATALOG_SHA256, normalize_tag, proposed_tags
from .triage_evidence import safe_evidence_path
from .trust_policy import is_protected_memory

FIELDS={'categories_json','tags_json','taxonomy_version'}
BATCH_SIZE=25
MAX_BATCH_BYTES=1024*1024


def eligible(path,meta):
    return (path.startswith('wiki/') and path.endswith('.md') and not path.endswith('/index.md')
            and path!='wiki/log.md' and meta.get('entity_kind')!='project_definition'
            and not is_protected_memory(path,meta))


def replace_fields(raw,updates):
    """Replace only scalar taxonomy lines; preserve all other bytes and newline style."""
    text=raw.decode(); parts=_frontmatter_parts(text)
    if parts is None: raise ValueError('missing_frontmatter')
    opening,metadata,suffix,newline=parts
    lines=metadata.split(newline); seen=set(); result=[]
    for line in lines:
        key,sep,_=line.partition(':')
        if sep and key in updates:
            if key in seen: raise ValueError('duplicate_taxonomy_field')
            seen.add(key); result.append(key+': '+yaml_scalar(updates[key]))
        else: result.append(line)
    result.extend(key+': '+yaml_scalar(value) for key,value in updates.items() if key not in seen)
    return (opening+newline.join(result)+suffix).encode()


def legacy_decision(meta,title='',text=''):
    labels=taxonomy_metadata(meta)
    raw=meta.get('tags_json',meta.get('tags',[]))
    if isinstance(raw,str):
        try:raw=json.loads(raw)
        except ValueError:raw=[]
    raw=[t for t in raw if isinstance(t,str)] if isinstance(raw,list) else []
    proposed=proposed_tags(title,text,{'tags':raw},limit=64)
    return {'labels':labels,'proposed':proposed,
            'discarded':sorted({t for t in raw if not normalize_tag(t) and t not in proposed})}


def seal(manifest):
    return {**manifest,'manifest_sha256':sha(encoded(manifest))}


def validate_manifest(root,manifest,kind):
    value={k:v for k,v in manifest.items() if k!='manifest_sha256'}
    if (manifest.get('manifest_sha256')!=sha(encoded(value)) or manifest.get('kind')!=kind
        or manifest.get('root')!=str(Path(root).resolve()) or manifest.get('version')!=TAXONOMY_VERSION
        or manifest.get('catalog_sha256')!=CATALOG_SHA256): raise ValueError('stale_or_invalid_manifest')


def _read_ownership(root,path):
    from .triage_store import DB_REL
    from .attributed_capture_store import _path
    database=_path(root,DB_REL)
    if not database.exists():return {}
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as db:
        row=db.execute('SELECT value FROM state WHERE key=?',('owned_metadata:'+path,)).fetchone()
    return json.loads(row[0]) if row else {}


def plan_wiki_normalization(root,*,batch_size=BATCH_SIZE):
    if type(batch_size) is not int or not 1<=batch_size<=200:raise ValueError('invalid_batch_size')
    root=Path(root).resolve(); pages=[]; skipped=[]; counts=Counter(); discarded=Counter()
    for path in sorted((root/'wiki').rglob('*.md')):
        relative=path.relative_to(root).as_posix(); raw=safe_evidence_path(root,relative).read_bytes()
        meta=parse_frontmatter(raw.decode()) or {}
        if not eligible(relative,meta): skipped.append(relative); continue
        if not any(k in meta for k in ('categories_json','tags_json','categories','tags')): continue
        decision=legacy_decision(meta,meta.get('title',''),raw.decode())
        updates={'categories_json':json.dumps(decision['labels']['categories'],ensure_ascii=False,separators=(',',':')),
                 'tags_json':json.dumps(decision['labels']['tags'],ensure_ascii=False,separators=(',',':')),
                 'taxonomy_version':TAXONOMY_VERSION}
        # Keep any legacy active representations consistent as well.
        for field in ('categories','tags'):
            if field in meta: updates[field]=updates[field+'_json']
        after=replace_fields(raw,updates); owned=_read_ownership(root,relative)
        owned_after={k:updates[k] for k,v in owned.items() if k in updates and meta.get(k)==v}
        row={'path':relative,'before_sha256':sha(raw),'after_sha256':sha(after),'after_bytes':len(after),'updates':updates,
             'owned_before':{k:owned[k] for k in owned_after},'owned_after':owned_after,**decision}
        counts.update(row['proposed']); discarded.update(row['discarded']); pages.append(row)
    return seal({'schema':1,'kind':'wiki-legacy-normalization','root':str(root),'version':TAXONOMY_VERSION,
                 'catalog_sha256':CATALOG_SHA256,'batch_size':batch_size,'max_batch_bytes':MAX_BATCH_BYTES,'pages':pages,'skipped':skipped,
                 'proposed_frequencies':dict(sorted(counts.items())), 'discarded_frequencies':dict(sorted(discarded.items()))})


def _batches(manifest):
    batch=[];size=0;number=0
    for row in manifest['pages']:
        if row['before_sha256']==row['after_sha256']:continue
        count=row['after_bytes']
        if count>MAX_BATCH_BYTES:raise ValueError('page_exceeds_operation_boundary')
        if batch and (len(batch)>=manifest['batch_size'] or size+count>MAX_BATCH_BYTES):
            yield 'catalog-'+manifest['manifest_sha256'][:32]+'-'+str(number),batch
            number+=1;batch=[];size=0
        batch.append(row);size+=count
    if batch:yield 'catalog-'+manifest['manifest_sha256'][:32]+'-'+str(number),batch


def _changes(root,operation_id,rows):
    prior=read_manifest(root,operation_id); result=[]
    for row in rows:
        path=safe_evidence_path(root,row['path']); raw=path.read_bytes(); current=sha(raw)
        meta=parse_frontmatter(raw.decode()) or {}
        if not eligible(row['path'],meta):raise ValueError('ineligible_target')
        if set(row['updates'])-FIELDS-{'categories','tags'}:raise ValueError('invalid_taxonomy_fields')
        if current==row['before_sha256']:
            after=replace_fields(raw,row['updates'])
        elif current==row['after_sha256'] and prior:
            entries=[e for e in prior['changes'] if e['path']==row['path']
                     and e['before_sha256']==row['before_sha256'] and e['after_sha256']==row['after_sha256']]
            if len(entries)!=1:raise ValueError('receipt_mismatch')
            after=read_history_bytes(root,entries[0]['after_blob'],row['after_sha256'])
        else:raise ValueError('stale_source')
        if sha(after)!=row['after_sha256'] or len(after)!=row['after_bytes']:raise ValueError('postimage_mismatch')
        result.append(FileChange(row['path'],row['before_sha256'],after))
    return result


def _ownership(root,rows,operation_id,*,undo=False):
    from .triage_store import DB_REL
    from .attributed_capture_store import _path
    database=_path(root,DB_REL)
    candidates=[r for r in rows if r['owned_before']]
    if not database.exists() or not candidates:return
    receipt=read_manifest(root,('undo-' if undo else '')+operation_id)
    if receipt is None:raise ValueError('ownership_receipt_missing')
    with closing(sqlite3.connect(database)) as db:
        db.execute('BEGIN IMMEDIATE')
        try:
            for row in candidates:
                expected=row['before_sha256'] if undo else row['after_sha256']
                if (sha(safe_evidence_path(root,row['path']).read_bytes())!=expected
                    or not any(e['path']==row['path'] and e['after_sha256']==expected for e in receipt['changes'])):
                    raise ValueError('ownership_page_receipt_changed')
                old,new=(row['owned_after'],row['owned_before']) if undo else (row['owned_before'],row['owned_after'])
                key='owned_metadata:'+row['path'];value=db.execute('SELECT value FROM state WHERE key=?',(key,)).fetchone()
                if value is None:continue
                current=json.loads(value[0]);changed=False
                for field,target in new.items():
                    if current.get(field)==old[field] and current.get(field)!=target:
                        current[field]=target;changed=True
                if changed:db.execute('UPDATE state SET value=? WHERE key=?',(encoded(current).decode(),key))
            db.commit()
        except BaseException:db.rollback();raise


def _operation_metadata(manifest):
    return {'purpose':'legacy_taxonomy_normalization','version':TAXONOMY_VERSION,
            'manifest_sha256':manifest['manifest_sha256']}


def _native_preflight(root,operation_id,kind,changes,metadata):
    if set(c.path for c in changes)&staged_paths(root):raise ValueError('path_already_staged')
    prior=_existing_operation_result(root,operation_id,kind,changes,metadata)
    if prior is not None:
        if prior['outcome']!='already_applied':raise ValueError('operation_receipt_conflict')
        return prior
    try:prepare_changes(root,changes,operation_kind=kind)
    except PreflightConflict as error:raise ValueError('native_preflight_conflict') from error
    return None


def preflight_wiki_normalization(root,manifest):
    root=Path(root).resolve();validate_manifest(root,manifest,'wiki-legacy-normalization')
    if (type(manifest.get('batch_size')) is not int or not 1<=manifest['batch_size']<=200
        or manifest.get('max_batch_bytes')!=MAX_BATCH_BYTES):raise ValueError('invalid_batch_size')
    for row in manifest['pages']:
        if row['before_sha256']==row['after_sha256']:
            if sha(safe_evidence_path(root,row['path']).read_bytes())!=row['before_sha256']:raise ValueError('stale_source')
    for operation_id,rows in _batches(manifest):
        changes=_changes(root,operation_id,rows)
        _native_preflight(root,operation_id,'triage',changes,_operation_metadata(manifest))


def apply_wiki_normalization(root,manifest,*,vault=None):
    """Preflight every batch; recheck every target under canonical mutation lock.

    A vault facade provides memo-before-mutation lock ordering. CLI constructs it;
    standalone callers use the same facade. Per-batch receipts permit resumption.
    """
    from .vault import Vault
    root=Path(root).resolve(); validate_manifest(root,manifest,'wiki-legacy-normalization')
    preflight_wiki_normalization(root,manifest)
    vault=vault or Vault(root); results=[]
    with vault._canonical_mutation_lock():
        preflight_wiki_normalization(root,manifest)
        for operation_id,rows in _batches(manifest):
            changes=_changes(root,operation_id,rows)
            receipt=apply_operation(root,operation_id=operation_id,kind='triage',changes=changes,
                                    metadata=_operation_metadata(manifest),_lock_held=True)
            results.append(receipt)
            if receipt['outcome'] not in {'applied','already_applied'}:raise ValueError('operation_conflict')
            _ownership(root,rows,operation_id)
    return results


def _undo_batch(root,manifest,operation_id,rows):
    original=read_manifest(root,operation_id)
    if original is None:return None
    changes=_changes_from_history(root,rows,original)
    undo_id='undo-'+operation_id
    metadata={'reason':'Undo legacy taxonomy normalization','undo_of':operation_id}
    # A prior undo receipt binds exact restored bytes and supports crash replay.
    if read_manifest(root,undo_id) is None:
        after_changes=[FileChange(r['path'],r['before_sha256'],
            read_history_bytes(root,next(e for e in original['changes'] if e['path']==r['path'])['after_blob'],r['after_sha256'])) for r in rows]
        _native_preflight(root,operation_id,'triage',after_changes,_operation_metadata(manifest))
    _native_preflight(root,undo_id,'undo',changes,metadata)
    return undo_id,changes,metadata


def _changes_from_history(root,rows,receipt):
    changes=[]
    if len(receipt['changes'])!=len(rows):raise ValueError('receipt_mismatch')
    for row in rows:
        entries=[e for e in receipt['changes'] if e['path']==row['path']
                 and e['before_sha256']==row['before_sha256'] and e['after_sha256']==row['after_sha256']]
        if len(entries)!=1:raise ValueError('receipt_mismatch')
        before=read_history_bytes(root,entries[0]['before_blob'],row['before_sha256'])
        changes.append(FileChange(row['path'],row['after_sha256'],before))
    return changes


def preflight_wiki_undo(root,manifest):
    root=Path(root).resolve();validate_manifest(root,manifest,'wiki-legacy-normalization')
    for operation_id,rows in _batches(manifest):_undo_batch(root,manifest,operation_id,rows)


def undo_wiki_normalization(root,manifest,*,vault=None):
    from .vault import Vault
    root=Path(root).resolve();preflight_wiki_undo(root,manifest);vault=vault or Vault(root);results=[]
    with vault._canonical_mutation_lock():
        preflight_wiki_undo(root,manifest)
        for operation_id,rows in reversed(list(_batches(manifest))):
            batch=_undo_batch(root,manifest,operation_id,rows)
            if batch is None:continue
            undo_id,changes,metadata=batch
            result=apply_operation(root,operation_id=undo_id,kind='undo',changes=changes,metadata=metadata,_lock_held=True)
            results.append(result)
            if result['outcome'] not in {'applied','already_applied'}:raise ValueError('undo_conflict')
            _ownership(root,rows,operation_id,undo=True)
    return results
