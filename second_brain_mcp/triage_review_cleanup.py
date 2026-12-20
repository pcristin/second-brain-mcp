"""Retire legacy taxonomy tasks without touching facts or human-authored reviews."""
import json
from .project_catalog import canonical_json,sha256
from .triage_review_selection import needs_owner_review,context_check_pending
from .triage_evidence import exact_review_block
from .memory_operation_journal import _safe_relative_path
from .memory_operations import FileChange,apply_operation


def _unchanged_generated_block(vault,rid,owned,block,bindings):
    if not bindings:return False
    if all(b.get('block_sha256')==sha256(block.encode()) for b in bindings):return True
    # Appending a review can change only the prior block's boundary newlines.
    try:
        manifest_path='raw/memory-operations/'+owned['operation_id']+'/manifest.json'
        manifest_bytes=_safe_relative_path(vault.root,manifest_path).read_bytes()
        manifest=json.loads(manifest_bytes)
        change=next(c for c in manifest['changes'] if c['path']=='reviews/inbox.md')
        blob=_safe_relative_path(vault.root,change['after_blob']).read_bytes()
        from .triage_save_events import _committed,head_revision
        hashes={manifest_path:sha256(manifest_bytes),change['after_blob']:change['after_sha256']}
        if sha256(blob)!=change['after_sha256'] or not _committed(vault.root,hashes,head_revision(vault.root)):return False
        original=exact_review_block(blob.decode(),rid)
        return block.rstrip('\n')==original.rstrip('\n') and all(b.get('block_sha256')==sha256(original.encode()) for b in bindings)
    except (ValueError,OSError,KeyError,StopIteration):return False


def retire_routine_reviews(vault,store,*,operation_id,reassess=False):
    vault._require_write()
    marker='routine_cleanup:'+operation_id
    plan=store.get_state(marker)
    if plan is None:
        proposals=store.all_proposals()
        routine=[p for p in proposals if (reassess or not p['active'] or (not needs_owner_review(p,store) and not context_check_pending(p,store) and not (vault.triage_config.mode=='preview' and p.get('eligible'))))]
        ids={p['proposal_id'] for p in routine};closed=[]
        inbox=vault.root/'reviews/inbox.md';text=inbox.read_text() if inbox.exists() else ''
        for rid in sorted({p.get('review_id') for p in routine}-{None,''}):
            # Original capture reviews have no materialization marker.
            owned=store.get_state('materialized_review:'+rid)
            if not owned or any(p['active'] and p.get('review_id')==rid and p['proposal_id'] not in ids for p in proposals):continue
            history=vault.root/'raw/memory-operations'/owned['operation_id']/'manifest.json'
            try:
                manifest=json.loads(history.read_text())
                if manifest['metadata'].get('review_id')!=rid:continue
                from .triage_save_events import _committed
                from .memory_operation_git import current_head
                if not _committed(vault.root,{history.relative_to(vault.root).as_posix():sha256(history.read_bytes())},current_head(vault.root)):continue
                block=exact_review_block(text,rid)
                bound=[store.get_state('review_binding:'+p['proposal_id'],{}) for p in routine if p.get('review_id')==rid]
                if not _unchanged_generated_block(vault,rid,owned,block,bound):continue
                closed.append(rid)
            except (ValueError,OSError,KeyError):continue
        requeue=sorted({p['job_id'] for p in routine if p.get('review_id') in closed}) if reassess else []
        plan={'proposal_ids':sorted(ids),'review_ids':closed,'requeue_job_ids':requeue,'reassess':reassess}
        # Persist before Git so restart can finish ledger retirement after a committed close.
        store.set_state(marker,plan)
    ids=plan['proposal_ids'];closed=plan['review_ids']
    if closed:
        def changes():
            inbox=vault.root/'reviews/inbox.md';before=inbox.read_bytes();text=before.decode()
            resolved=vault.root/'reviews/resolved.md';old=resolved.read_bytes() if resolved.exists() else None
            after=(old or b'# Resolved Reviews\n').decode()
            selected=store.get_proposals(ids)
            live=store.all_proposals()
            for rid in closed:
                block=exact_review_block(text,rid)
                # Recheck binding under the same canonical mutation lock.
                if any(p['active'] and p.get('review_id')==rid and p['proposal_id'] not in ids for p in live):raise ValueError('changed_review')
                bound=[store.get_state('review_binding:'+p['proposal_id'],{}) for p in selected if p.get('review_id')==rid]
                owned=store.get_state('materialized_review:'+rid,{})
                if not _unchanged_generated_block(vault,rid,owned,block,bound):raise ValueError('changed_review')
                text=text.replace(block,'',1)
                after+='\n'+block.replace('- Status: unresolved','- Status: resolved',1).rstrip()+'\n- Resolution: '+('Generated task retired for Jev reassessment; no factual judgment resolved.' if reassess else 'Routine triage task retired; decision audit retained.')+'\n- Audit operation: '+operation_id+'\n'
            return [FileChange('reviews/inbox.md',sha256(before),text.encode()),FileChange('reviews/resolved.md',sha256(old) if old is not None else None,after.encode())]
        metadata={'plan_sha256':sha256(canonical_json(plan).encode()),'retired_proposals':len(ids),'closed_reviews':len(closed)}
        result=apply_operation(vault.root,operation_id=operation_id,kind='triage',changes=[],metadata=metadata,change_factory=changes)
        if result['outcome']=='conflict':raise ValueError('cleanup_conflict')
    requeued=0
    with store.transaction() as db:
        for pid in ids:db.execute('UPDATE proposals SET active=0 WHERE proposal_id=?',(pid,))
        for row in db.execute("SELECT notice_id,data FROM outbox WHERE state IN ('ready','failed')").fetchall():
            if set(json.loads(row['data'])['proposal_ids'])&set(ids):db.execute("UPDATE outbox SET state='cancelled' WHERE notice_id=?",(row['notice_id'],))
        for rid in closed:
            job=store.get_state('materialized_review:'+rid,{})
            db.execute("UPDATE jobs SET state='completed',lease_token='',lease_until=0 WHERE job_id=? AND state='pending_review'",(job.get('job_id',''),))
        receipt='reassessment_requeued:'+operation_id
        if not db.execute('SELECT 1 FROM state WHERE key=?',(receipt,)).fetchone():
            for jid in plan.get('requeue_job_ids',[]):
                row=db.execute('SELECT data,state FROM jobs WHERE job_id=?',(jid,)).fetchone()
                if row is None or row['state']=='running':continue
                data=json.loads(row['data'])
                if data.get('review_id') in closed:data['review_id']=''
                data['reason']='';data['passage_results']={}
                db.execute("UPDATE jobs SET data=?,state='ready',lane='retry',not_before=0,lease_token='',lease_until=0 WHERE job_id=?",(canonical_json(data),jid))
                db.execute('DELETE FROM state WHERE key LIKE ?',('request_failures:'+jid+':%',))
                generation=store.get_state('review_generation:'+jid,0)+1
                db.execute('INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',('review_generation:'+jid,canonical_json(generation)))
                requeued+=1
            db.execute('INSERT INTO state(key,value) VALUES(?,?)',(receipt,'true'))
    for p in store.all_proposals():
        if not reassess and p['active'] and p.get('review_id') and needs_owner_review(p,store):store.enqueue_notice(p['review_id'],p['proposal_id'])
    return {'retired_proposals':len(ids),'closed_reviews':len(closed),'requeued_jobs':requeued,'operation_id':operation_id}
