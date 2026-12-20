"""Narrow owner tools over durable triage decisions; reads never contact Jev."""
import base64
import json
import re
from .project_catalog import canonical_json,sha256
from .triage_store import TriageStore,DB_REL
from .owner_decision_groups import project_triage_proposals, owner_decision_groups

class TriageReadService:
    """Read durable triage state with only a root and immutable configuration."""
    def __init__(self, root, config):
        self.root = root
        self.triage_config = config

    def preview_triage(self,scope='',limit=5,cursor='',review_id=''):
        if not isinstance(scope,str) or len(scope)>200 or isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=20 or (review_id and not re.fullmatch('[0-9a-f]{16}',review_id)):raise ValueError('invalid_triage_query')
        store=TriageStore(self.root) if (self.root/DB_REL).exists() else None
        proposals=[p for p in store.all_proposals() if p['active'] and (not review_id or p.get('review_id')==review_id)] if store else []
        proposals,projection=project_triage_proposals(self.root,proposals,scope)
        groups=owner_decision_groups(proposals,store,limit=limit,root=self.root,project_id=projection['scope_resolution']['project_id'])
        digest=sha256(canonical_json({'proposals':proposals,'projection':projection['snapshot_sha256'],'owner_decisions':groups['snapshot_sha256']}).encode());offset=0
        if cursor:
            try:
                if len(cursor)>2048:raise ValueError()
                decoded=json.loads(base64.urlsafe_b64decode(cursor.encode()))
                if decoded['snapshot']!=digest or decoded['scope']!=scope or decoded['review_id']!=review_id:raise ValueError()
                offset=decoded['offset']
                if isinstance(offset,bool) or not isinstance(offset,int) or offset<0:raise ValueError()
            except (ValueError,KeyError,TypeError):raise ValueError('stale_triage_cursor') from None
        end=offset+limit
        next_cursor=base64.urlsafe_b64encode(canonical_json({'snapshot':digest,'scope':scope,'review_id':review_id,'offset':end}).encode()).decode() if end<len(proposals) else ''
        return {'proposals':proposals[offset:end],'next_cursor':next_cursor,'snapshot_sha256':digest,'owner_decisions':groups,'scope_resolution':projection['scope_resolution']}

    def triage_status(self,job_id=''):
        if job_id and not re.fullmatch('[0-9a-f]{64}',job_id):raise ValueError('invalid_job_id')
        config=self.triage_config
        store=None
        result={'enabled':config.enabled,'mode':config.mode,'provider':'typesafe','model':config.model,'policy_version':config.policy_version,'queue_depth':0,'oldest_job_age_seconds':0,'pending_verification':0,'job':None,'next_due_utc':'','last_review':None,'validation':None,'delivery_errors':0,'configuration_error':config.error}
        if (self.root/DB_REL).exists():
            store=TriageStore(self.root);result.update(store.status(job_id))
            result.update({'next_due_utc':store.get_state('next_due_utc',''),'last_review':store.get_state('last_review'),'validation':store.get_state('validation')})
            with store.connection() as db:result['delivery_errors']=db.execute("SELECT COUNT(*) FROM outbox WHERE state IN ('delivery_unknown','failed')").fetchone()[0]
            from .triage_recovery import attention_summary
            result.update(attention_summary(store,self))
            result['last_attention_recovery']=store.get_state('last_attention_recovery')
        from .triage_inventory import review_inventory
        result['review_inventory']=review_inventory(self.root,store)
        return result
