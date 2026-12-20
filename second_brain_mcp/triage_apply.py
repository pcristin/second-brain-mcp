"""Hash-bound, metadata-only triage writes through the recoverable operation engine."""
from __future__ import annotations
import json
import re
from .frontmatter import _frontmatter_parts,parse_frontmatter,yaml_scalar
from .project_catalog import canonical_json,sha256
from .triage_evidence import build_triage_bundle,safe_evidence_path,exact_review_block,OWNED_FIELDS,input_fingerprint,owned_metadata_for
from .triage_policy import evaluate_eligibility
from .triage_store import TriageStore, EVIDENCE_PATH_SQL, REVIEW_ID_SQL
from .memory_operations import FileChange,apply_operation


def action_identity(proposal):
    return (proposal['job_id'],proposal['path'],proposal['action'],proposal.get('category'),proposal.get('project_id'),proposal.get('target_path'),canonical_json(proposal.get('categories')),canonical_json(proposal.get('tags')),proposal.get('taxonomy_version'))


def automatic_operation_id(proposal_ids):
    return 'triage-'+sha256(canonical_json(sorted(proposal_ids)).encode())[:40]


def _ids(ids,limit=5):
    if not isinstance(ids,list) or not 1<=len(ids)<=limit or len(set(ids))!=len(ids) or any(not isinstance(x,str) or not re.fullmatch('[0-9a-f]{64}',x) for x in ids):
        raise ValueError('invalid_proposal_ids')


def _proposals(store,ids,limit=5):
    _ids(ids,limit)
    proposals=store.get_proposals(ids)
    if len(proposals)!=len(ids):raise ValueError('unknown_proposal')
    return proposals


def _active_proposals(db, column, values):
    if not values:
        return []
    placeholders = ','.join('?' for _ in values)
    rows = db.execute(
        f'SELECT data FROM proposals WHERE active=1 AND {column} IN ({placeholders}) ORDER BY proposal_id',
        tuple(values),
    )
    return [{**json.loads(row[0]), 'active': True} for row in rows]


def _check(vault,proposal,store,mode,review_id):
    if not proposal['active']:raise ValueError('inactive_proposal')
    if not vault.triage_config.enabled:raise ValueError('triage_disabled')
    if (proposal['model'],proposal['policy_version'])!=(vault.triage_config.model,vault.triage_config.policy_version):raise ValueError('stale_policy')
    bound=proposal.get('review_id','')
    if mode=='reviewed' and (not review_id or review_id!=bound):raise ValueError('review_binding')
    if bound:
        block=exact_review_block((vault.root/'reviews/inbox.md').read_text(),bound)
        binding=store.get_state('review_binding:'+proposal['proposal_id'])
        if not binding or binding.get('review_id')!=bound or binding.get('block_sha256')!=sha256(block.encode()):raise ValueError('review_binding')
    if proposal['action']=='operational_review':
        if mode!='reviewed':raise ValueError('ineligible')
        auth=store.get_state('auth_suspended')
        if proposal['reasons'][0] in {'auth','not_configured'} and auth and auth.get('fingerprint')==vault.triage_config.credential_fingerprint:raise ValueError('ineligible')
        return None
    if any(proposal['decision'].get(k)!=proposal[k] for k in ('model','policy_version')):raise ValueError('stale_policy')
    for field,reason in (('source_hashes','stale_source'),('candidate_hashes','stale_candidate')):
        for path,expected in proposal[field].items():
            target=safe_evidence_path(vault.root,path)
            if not target.is_file():raise ValueError(reason)
            raw=target.read_bytes()
            if sha256(raw)!=expected:
                if field!='candidate_hashes' or input_fingerprint(raw,owned_metadata=owned_metadata_for(vault.root,path))!=proposal.get('candidate_fingerprints',{}).get(path):raise ValueError(reason)
    bundle=build_triage_bundle(vault,proposal['path'],review_id=bound)
    if bundle['catalog_sha256']!=proposal['catalog_sha256']:raise ValueError('stale_catalog')
    if bundle['reasons']:raise ValueError('blocked_evidence')
    # Automatic authority must also come from committed evidence, never a dirty candidate.
    from .triage_save_events import _committed
    from .memory_operation_git import current_head
    hashes={**proposal['source_hashes'],**{path:sha256(safe_evidence_path(vault.root,path).read_bytes()) for path in proposal['candidate_hashes']}}
    if not _committed(vault.root,hashes,current_head(vault.root)):raise ValueError('uncommitted_evidence')
    eligibility=evaluate_eligibility(proposal['decision'],bundle,store.get_state('validation',{}))
    matches=[a for a in eligibility['actions'] if all(a.get(k)==proposal.get(k) for k in ('action','category','project_id','target_path','categories','tags','taxonomy_version'))]
    if len(matches)!=1:raise ValueError('invalid_proposal_action')
    action=matches[0]
    if mode=='automatic':
        if vault.triage_config.mode!='automatic' or not action['eligible']:raise ValueError('ineligible')
    elif any(r not in {'evaluation_unvalidated','confidence_or_abstention'} for r in action['reasons']):raise ValueError('ineligible')
    if proposal['action']=='classify' and proposal.get('category')=='unclear':raise ValueError('ineligible')
    if proposal['action'] not in {'classify','taxonomy','membership','exact_duplicate'}:raise ValueError('unsupported_action')
    if proposal['path'].startswith('reviews/') and proposal['action']!='exact_duplicate':raise ValueError('review_requires_promotion')
    return bundle


def _metadata_bytes(original,fields):
    text=original.decode();parts=_frontmatter_parts(text)
    if not parts:raise ValueError('frontmatter_required')
    opening,metadata,suffix,newline=parts
    lines=[line for line in metadata.split(newline) if line.partition(':')[0] not in fields]
    lines.extend(k+': '+yaml_scalar(v) for k,v in sorted(fields.items()))
    return (opening+newline.join(lines)+suffix).encode()


def _receipt(result,ids,review_id=''):
    if result['outcome']=='conflict':raise ValueError('triage_operation_conflict')
    return {'operation_id':result['operation_id'],'already_applied':result['outcome']=='already_applied','paths':result['changed_paths'],'commit':{'committed':True,'rev':result['commit'] or ''},'proposal_ids':ids,'review_id':review_id}


def apply_triage_proposals(vault,proposal_ids,operation_id,*,mode,review_id='',lease=None):
    vault._require_write();_ids(proposal_ids)
    if mode not in {'automatic','reviewed'}:raise ValueError('invalid_apply_mode')
    store=TriageStore(vault.root);proposals=_proposals(store,proposal_ids)
    owned={}
    def changes():
        grouped={};duplicates=[]
        for proposal in proposals:
            _check(vault,proposal,store,mode,review_id)
            if proposal['action']=='operational_review':continue
            if proposal['action']=='exact_duplicate':
                if not proposal.get('review_id'):raise ValueError('duplicate_requires_review_resolution')
                duplicates.append(proposal);continue
            path=proposal['path'];fields=grouped.setdefault(path,{})
            if proposal['action']=='classify':
                category=proposal['category']
                if 'triage_category' in fields and fields['triage_category']!=category:raise ValueError('contradictory_proposals')
                fields['triage_category']=category
            elif proposal['action']=='taxonomy':
                from .memory_taxonomy import taxonomy_metadata
                normalized=taxonomy_metadata(proposal)
                if normalized!={'categories':proposal['categories'],'tags':proposal['tags']}:raise ValueError('invalid_taxonomy_labels')
                labels={'categories_json':canonical_json(proposal['categories']),'tags_json':canonical_json(proposal['tags']),'taxonomy_version':proposal['taxonomy_version']}
                if any(k in fields and fields[k]!=v for k,v in labels.items()):raise ValueError('contradictory_proposals')
                fields.update(labels)
            else:
                existing=json.loads((parse_frontmatter((vault.root/path).read_text()) or {}).get('project_memberships_json','[]'))
                if not isinstance(existing,list):raise ValueError('invalid_membership_metadata')
                members=json.loads(fields.get('project_memberships_json',canonical_json(existing)))
                pid=proposal['project_id']
                member={'project_id':pid,'citations':proposal['citations'],'decision_id':proposal['proposal_id']}
                members=[m for m in members if m.get('project_id')!=pid]+[member]
                fields['project_memberships_json']=canonical_json(sorted(members,key=lambda m:m['project_id']))
        output=[]
        for path,fields in grouped.items():
            fields.update({'triage_decision_id':sha256(canonical_json(sorted(proposal_ids)).encode()),'triage_operation_id':operation_id})
            original=(vault.root/path).read_bytes();owned[path]=fields
            output.append(FileChange(path,sha256(original),_metadata_bytes(original,fields)))
        complete_reviews={rid for rid in {p.get('review_id') for p in proposals} if rid and store.get_state('materialized_review:'+rid)}
        if complete_reviews:
            selected_actions={action_identity(p) for p in proposals}
            with store.connection() as db:
                for active in _active_proposals(db, REVIEW_ID_SQL, complete_reviews):
                    if action_identity(active) not in selected_actions:
                        complete_reviews.discard(active['review_id'])
        if duplicates or complete_reviews:
            # Resolve generated taxonomy reviews only after all their actions finish.
            inbox='reviews/inbox.md';resolved='reviews/resolved.md'
            original=(vault.root/inbox).read_bytes();text=original.decode()
            resolved_before=(vault.root/resolved).read_bytes() if (vault.root/resolved).exists() else None
            resolved_text=(resolved_before or b'# Resolved Reviews\n').decode()
            for rid in sorted({p['review_id'] for p in duplicates}|complete_reviews):
                block=exact_review_block(text,rid)
                duplicate=next((p for p in duplicates if p['review_id']==rid),None)
                reason='Exact retained evidence already handled at '+duplicate['target_path'] if duplicate else 'Stored taxonomy and project verification completed.'
                changed=block.replace('- Status: unresolved','- Status: resolved',1).rstrip()+'\n- Resolution: '+reason+'\n\n'
                text=text.replace(block,changed,1);resolved_text+='\n'+changed
            output.extend([FileChange(inbox,sha256(original),text.encode()),FileChange(resolved,sha256(resolved_before) if resolved_before is not None else None,resolved_text.encode())])
        return output
    result=apply_operation(vault.root,operation_id=operation_id,kind='triage',changes=[],metadata={'proposal_ids':sorted(proposal_ids),'review_id':review_id,'mode':mode},change_factory=changes,mutation_guard=(lambda:store.fenced_lease(*lease)) if lease else None)
    receipt=_receipt(result,proposal_ids,review_id)
    # On replay reconstruct ownership from committed bytes, and never exempt caller-edited values.
    if result['outcome']=='already_applied':
        manifest=json.loads((vault.root/'raw/memory-operations'/operation_id/'manifest.json').read_text())
        for item in manifest['changes']:
            path=item['path'];target=vault.root/path
            if target.is_file() and sha256(target.read_bytes())==item['after_sha256']:
                meta=parse_frontmatter(target.read_text()) or {};owned[path]={k:meta[k] for k in OWNED_FIELDS if k in meta}
    with store.transaction() as db:
        for path,fields in owned.items():
            previous=store.get_state('owned_metadata:'+path,{})
            db.execute('INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',('owned_metadata:'+path,canonical_json({**previous,**fields})))
        satisfied={action_identity(p) for p in proposals}
        for stored in _active_proposals(db, 'job_id', {p['job_id'] for p in proposals}):
            if action_identity(stored) in satisfied:db.execute('UPDATE proposals SET active=0 WHERE proposal_id=?',(stored['proposal_id'],))
    rebind_remaining(vault,store,proposals)
    from .triage_failures import retry_operation
    for proposal in proposals:
        if proposal['action']=='operational_review':retry_operation(store,proposal,operation_id)
    from .mutation_embedding_refresh import refresh_after_committed_mutation
    refresh_after_committed_mutation(vault)
    return receipt


def rebind_remaining(vault,store,applied):
    # Immutable decision audits retain their original input hashes and digest.
    paths={p['path']:p for p in applied}
    with store.connection() as db:
        remaining_proposals=_active_proposals(db, EVIDENCE_PATH_SQL, paths)
    for remaining in remaining_proposals:
        if remaining['action']=='operational_review':continue
        bundle=build_triage_bundle(vault,remaining['path'],review_id=remaining.get('review_id',''))
        if bundle['input_fingerprint']!=remaining['input_fingerprint']:continue
        remaining['source_hashes']=bundle['source_hashes']
        with store.transaction() as db:db.execute('UPDATE proposals SET data=? WHERE proposal_id=? AND active=1',(canonical_json(remaining),remaining['proposal_id']))
    for jid in {p['job_id'] for p in applied}:
        with store.connection() as db:
            if db.execute('SELECT 1 FROM proposals WHERE job_id=? AND active=1 LIMIT 1',(jid,)).fetchone():continue
        rid=next((p.get('review_id') for p in applied if p['job_id']==jid and p.get('review_id')),None)
        if rid:
            try:exact_review_block((vault.root/'reviews/inbox.md').read_text(),rid)
            except (OSError,ValueError):
                with store.transaction() as db:db.execute("UPDATE jobs SET state='completed',lease_until=0,lease_token='' WHERE job_id=? AND state='pending_review'",(jid,))


def materialize_triage_review(vault,proposal_ids,job_id,*,review_key=None):
    vault._require_write();store=TriageStore(vault.root);proposals=_proposals(store,proposal_ids,limit=64)
    if any(p['job_id']!=job_id or not p['active'] for p in proposals):raise ValueError('review_binding')
    existing={p.get('review_id','') for p in proposals}-{''}
    if len(existing)>1:raise ValueError('review_binding')
    if review_key is None:
        generation=store.get_state('review_generation:'+job_id,0)
        review_key=sha256(canonical_json([job_id,generation]).encode()) if generation else job_id
    rid=next(iter(existing),sha256(('triage-review:'+review_key).encode())[:16])
    path='reviews/inbox.md';target=vault.root/path
    operation=None
    if not existing:
        title=str(proposals[0].get('title',proposals[0]['path'])).replace('\n',' ').replace('\r',' ')[:200]
        heading='## Triage verification: '+title+' '+rid
        block=heading+'\n- Review ID: '+rid+'\n- Status: unresolved\n- Privacy: personal\n- Context: Verify stored taxonomy or project membership proposals.\n  - Proposals: '+','.join(sorted(proposal_ids))+'\n  - Evidence: '+', '.join(sorted({p['path'] for p in proposals}))+'\n\n'
        def changes():
            for proposal in proposals:
                for evidence,expected in proposal['source_hashes'].items():
                    if sha256(safe_evidence_path(vault.root,evidence).read_bytes())!=expected:raise ValueError('stale_source')
            original=target.read_bytes() if target.exists() else None
            return [FileChange(path,sha256(original) if original is not None else None,(original or b'# Review Inbox\n\n')+block.encode())]
        # Prepare linkage before Git commit; reconciliation accepts it only with the committed manifest.
        store.set_state('materialized_review:'+rid,{'operation_id':'triage-review-'+review_key[:32],'job_id':job_id})
        result=apply_operation(vault.root,operation_id='triage-review-'+review_key[:32],kind='triage',changes=[],metadata={'job_id':job_id,'proposal_ids':sorted(proposal_ids),'review_id':rid},change_factory=changes)
        operation=_receipt(result,proposal_ids,rid)
    block=exact_review_block(target.read_text(),rid)
    with store.transaction() as db:
        if not existing:
            db.execute('INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',('materialized_review:'+rid,canonical_json({'operation_id':'triage-review-'+review_key[:32],'job_id':job_id})))
        for proposal in proposals:
            proposal['review_id']=rid
            db.execute('UPDATE proposals SET data=? WHERE proposal_id=?',(canonical_json(proposal),proposal['proposal_id']))
            db.execute('INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',('review_binding:'+proposal['proposal_id'],canonical_json({'review_id':rid,'block_sha256':sha256(block.encode())})))
    return {'review_id':rid,'operation':operation}
