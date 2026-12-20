"""UTC three-day reviews with bounded, persistent enumeration continuations."""
from datetime import datetime,timezone
import time
from .project_catalog import canonical_json,sha256
from .triage_save_events import reconcile_saved_inputs
from .reviews import review_items
from .triage_review_selection import needs_owner_review

def enumeration_fingerprint(vault):
    paths=sorted(p.relative_to(vault.root).as_posix() for p in (vault.root/'wiki').rglob('*.md') if not p.is_symlink())
    inbox=vault.root/'reviews/inbox.md'
    if inbox.exists():paths.extend(sorted(r['review_id'] for r in review_items(inbox.read_text(),default_status='unresolved') if r['status']=='unresolved' and not r['title'].startswith('Triage verification: ')))
    return sha256(canonical_json(paths).encode())

def seed_backlog(vault,store,*,cursor='',limit=500):
    return reconcile_saved_inputs(vault,cursor=cursor,limit=limit)

def run_retrospective(vault,store,*,now,force=False):
    if not vault.triage_config.enabled:return {'state':'disabled','complete':False,'examined':0}
    cycle=store.begin_review(now,force)
    if cycle['state']!='started':return {'state':cycle['state'],'complete':False,'examined':0}
    fingerprint=enumeration_fingerprint(vault);counts=cycle['counts'];cursor=cycle['cursor']
    if counts.get('enumeration_fingerprint',fingerprint)!=fingerprint:cursor='';counts={}
    started=time.monotonic();examined=0;activated=0
    while examined<vault.triage_config.scan_limit and time.monotonic()-started<vault.triage_config.scan_seconds:
        result=seed_backlog(vault,store,cursor=cursor,limit=min(25,vault.triage_config.scan_limit-examined))
        examined+=result['examined'];activated+=result['activated'];cursor=result['next_cursor']
        if not cursor:break
    counts.update({'enumeration_fingerprint':fingerprint,'examined':counts.get('examined',0)+examined,'activated':counts.get('activated',0)+activated,'pending_verification':store.status()['pending_verification']})
    store.checkpoint_review(cycle['review_token'],cursor,counts)
    if not cursor:
        store.complete_review(cycle['review_token'],now)
        if vault.write_enabled:
            from .triage_review_cleanup import retire_routine_reviews
            cleanup_id='triage-retire-'+sha256((cycle['started_at']+fingerprint).encode())[:32]
            retire_routine_reviews(vault,store,operation_id=cleanup_id)
        # Notices are idempotent; notification support is installed independently.
        if hasattr(store,'enqueue_notice'):
            for proposal in store.all_proposals():
                if proposal['active'] and proposal.get('review_id') and needs_owner_review(proposal,store):store.enqueue_notice(proposal['review_id'],proposal['proposal_id'])
    return {'state':'completed' if not cursor else 'continuation','complete':not bool(cursor),'examined':examined,'activated':activated,'next_cursor':cursor}
