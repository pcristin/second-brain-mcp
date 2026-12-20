"""Bounded administrative recovery. Uncertain evidence is never approved here."""
from collections import Counter
import json
import time
import uuid
from .project_catalog import canonical_json, sha256
from .reviews import review_items, review_provenance
from .triage_snapshot import wiki_metadata
from .triage_inbox_resolution import evidence_generation
from .triage_review_selection import owner_proposals, context_check_pending
from .triage_save_events import _committed, head_revision

POLICY = 'attention-recovery-v1'
QUIET_SECONDS = 72*3600


def reconcile_resolved_jobs(vault, store):
    """A committed resolved block closes a task; it does not verify its facts."""
    with vault._wiki_source_read_lock(), vault._mutation_lock():
        paths = ['reviews/inbox.md', 'reviews/resolved.md']
        raw = {p:(vault.root/p).read_bytes() for p in paths if (vault.root/p).is_file()}
        if not _committed(vault.root, {p:sha256(b) for p,b in raw.items()}, head_revision(vault.root)):
            return 0
        inbox = review_items(raw.get(paths[0], b'').decode(), default_status='unresolved')
        live = {r['review_id'] for r in inbox if r['status']=='unresolved'}
        resolved = {r['review_id'] for r in inbox + review_items(raw.get(paths[1], b'').decode(), default_status='resolved') if r['status']=='resolved'}
        count = 0
        with store.transaction() as db:
            for row in db.execute("SELECT job_id,data FROM jobs WHERE state='pending_review'").fetchall():
                job = json.loads(row['data']);rid = job.get('review_id')
                active = db.execute('SELECT 1 FROM proposals WHERE job_id=? AND active=1 LIMIT 1',(row['job_id'],)).fetchone()
                if rid and rid in resolved and rid not in live and not active:
                    job['reason']='review_resolved_evidence_retained'
                    db.execute("UPDATE jobs SET state='completed',data=? WHERE job_id=?",(canonical_json(job),row['job_id']))
                    count += 1
        return count


def reconcile_delivery(store, now):
    """Keep unknown acknowledgements intact; record obsolete action separately."""
    proposals = {p['proposal_id']:p for p in store.all_proposals(active_only=True)}
    actionable = {p['proposal_id'] for p in owner_proposals(list(proposals.values()),store)}
    count = 0
    with store.transaction() as db:
        for row in db.execute("SELECT * FROM outbox WHERE state IN ('ready','failed','delivery_unknown')").fetchall():
            ids=set(json.loads(row['data'])['proposal_ids'])
            if ids & actionable:continue
            # Unknown attempt state/receipt must never be rewritten to delivered.
            marker='delivery_reconciliation:'+row['notice_id']
            value={'policy':POLICY,'reason':'no_current_owner_action','state_preserved':row['state'],
                   'proposal_ids':sorted(ids),'recorded_at':now.isoformat()}
            if not db.execute('SELECT 1 FROM state WHERE key=?',(marker,)).fetchone():
                db.execute('INSERT INTO state(key,value) VALUES(?,?)',(marker,canonical_json(value)))
                count+=1
            if row['state'] in {'ready','failed'}:
                db.execute("UPDATE outbox SET state='cancelled' WHERE notice_id=?",(row['notice_id'],))
    return count


def attention_summary(store, vault=None):
    proposals=store.all_proposals(active_only=True)
    owner_jobs={p['job_id'] for p in owner_proposals(proposals,store)}
    contextual={p['job_id'] for p in proposals if p['active'] and context_check_pending(p,store)}
    with store.connection() as db:
        receipts={r['key'].split(':',1)[1]:json.loads(r['value']) for r in db.execute("SELECT key,value FROM state WHERE key LIKE 'attention_recovery:%'")}
        dispositions=Counter()
        text=(vault.root/'reviews/inbox.md').read_text() if vault and (vault.root/'reviews/inbox.md').exists() else ''
        current_reviews={r['review_id']:r for r in review_items(text,default_status='unresolved') if r['status']=='unresolved'}
        records=None
        for row in db.execute("SELECT job_id,data FROM jobs WHERE state='pending_review'"):
            job=json.loads(row['data']);receipt=receipts.get(job.get('review_id'),{})
            explicit=receipt.get('choice')=='owner_judgment' and min(receipt.get('confidence',0),receipt.get('selected_probability',0))>=.95
            if explicit and vault:
                from .triage_evidence import exact_review_block
                review=current_reviews.get(job.get('review_id'))
                if review:
                    if records is None:records=wiki_metadata(vault.root)
                    block=exact_review_block(text,review['review_id'])
                    fingerprint=sha256((POLICY+evidence_generation(vault,review,block,records)+block).encode())
                    explicit=receipt.get('fingerprint')==fingerprint
                else:explicit=False
            if row['job_id'] in owner_jobs or explicit:dispositions['owner_action_required']+=1
            elif row['job_id'] in contextual or job.get('review_id') and (not receipt or receipt.get('choice')=='owner_judgment' or receipt.get('status') in {'provider_unavailable','local_unavailable','budget_deferred','stale','uncommitted'}):dispositions['autonomous_pending']+=1
            else:dispositions['retained_unverified']+=1
        delivery_action=0;reconciled=0
        actionable={p['proposal_id'] for p in owner_proposals(proposals,store)}
        for row in db.execute("SELECT * FROM outbox WHERE state IN ('delivery_unknown','failed')"):
            if set(json.loads(row['data'])['proposal_ids']) & actionable:delivery_action+=1
            elif db.execute('SELECT 1 FROM state WHERE key=?',('delivery_reconciliation:'+row['notice_id'],)).fetchone():reconciled+=1
        recovery_failures=sum(r.get('attempts',0)>=3 and r.get('status') in {'provider_unavailable','local_unavailable'} for r in receipts.values())
    return {**{k:dispositions[k] for k in ('owner_action_required','autonomous_pending','retained_unverified')},
            'delivery_action_required':delivery_action,'delivery_reconciled':reconciled,
            'recovery_failures':recovery_failures}


def run_recovery(vault, store, client, *, now, limit=3):
    if not 1<=limit<=20:raise ValueError('invalid_recovery_limit')
    if not vault.triage_config.enabled or vault.triage_config.mode!='automatic' or not vault.write_enabled:
        return {'state':'disabled','processed':0,'outcomes':{}}
    token=uuid.uuid4().hex;instant=now.timestamp();started=time.monotonic()
    with store.transaction() as db:
        row=db.execute("SELECT value FROM state WHERE key='attention_recovery_lease'").fetchone()
        if row and json.loads(row[0]).get('until',0)>instant:return {'state':'busy','processed':0,'outcomes':{}}
        lease={'token':token,'until':instant+900}
        db.execute("INSERT INTO state VALUES('attention_recovery_lease',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(canonical_json(lease),))
    outcomes=Counter();count=0
    try:
        # Read-only generation includes privacy and lifecycle edits, excluding bookkeeping.
        records=wiki_metadata(vault.root)
        inbox=vault.root/'reviews/inbox.md'
        from .triage_evidence import exact_review_block
        from .triage_inbox_resolution import assess_inbox_review
        from .triage_review_cleanup import retire_routine_reviews
        # Existing operation journal supplies changed-block guards and replay safety.
        proposals=store.all_proposals()
        cleanup_generation=sha256(canonical_json({'inbox':sha256(inbox.read_bytes()) if inbox.exists() else '',
            'bindings':{p['proposal_id']:store.get_state('review_binding:'+p['proposal_id'],{}) for p in proposals if p['active']},
            'proposals':proposals,'assessments':{
            p['proposal_id']:store.get_state('owner_assessment:'+p['proposal_id'],{}) for p in proposals if p['active']}}).encode())
        try:retire_routine_reviews(vault,store,operation_id='attention-cleanup-'+cleanup_generation[:32])
        except ValueError:
            # A changed review invalidates that cleanup plan, not all other recovery.
            outcomes['cleanup_deferred']+=1
        text=inbox.read_text() if inbox.exists() else ''
        reviews=review_items(text,default_status='unresolved')
        for review in reviews:
            if count>=limit or time.monotonic()-started>=60:break
            if review['status']!='unresolved' or review['title'].startswith('Triage verification:'):continue
            rid=review['review_id'];block=exact_review_block(text,rid)
            generation=evidence_generation(vault,review,block,records)
            fingerprint=sha256((POLICY+generation+block).encode())
            key='attention_recovery:'+rid;previous=store.get_state(key,{})
            if previous.get('fingerprint')==fingerprint and previous.get('next_at',0)>instant:continue
            try:
                result=assess_inbox_review(vault,store,client,rid,now=now,apply=True)
            except (OSError,ValueError,UnicodeError):
                result={'status':'local_unavailable'}
            status=result['status'];count+=1;outcomes[status]+=1
            failure=status in {'provider_unavailable','local_unavailable','budget_deferred','stale','uncommitted'}
            attempts=(previous.get('attempts',0)+1) if previous.get('fingerprint')==fingerprint else 1
            delay=min(6*3600,300*2**min(attempts-1,7)) if failure else QUIET_SECONDS
            if result.get('retry_after_seconds') is not None:
                delay=max(delay,min(24*3600,max(0,result['retry_after_seconds'])))
            receipt={k:v for k,v in result.items() if k!='detail'}
            receipt.update(policy=POLICY,fingerprint=fingerprint,attempts=attempts,recorded_at=now.isoformat(),next_at=instant+delay)
            store.set_state(key,receipt)
            store.set_state('attention_recovery_attempt:'+rid+':'+uuid.uuid4().hex,receipt)
        closed=reconcile_resolved_jobs(vault,store)
        delivered=reconcile_delivery(store,now)
        result={'state':'completed','processed':count,'outcomes':dict(outcomes),'reconciled_jobs':closed,'reconciled_notices':delivered}
        store.set_state('last_attention_recovery',{**result,'recorded_at':now.isoformat()})
        return result
    finally:
        with store.transaction() as db:
            row=db.execute("SELECT value FROM state WHERE key='attention_recovery_lease'").fetchone()
            if row and json.loads(row[0]).get('token')==token:db.execute("DELETE FROM state WHERE key='attention_recovery_lease'")
