"""Structured outputs for project and Jev triage tools."""
def obj(properties,required):return {'type':'object','properties':properties,'required':required,'additionalProperties':False}
ANY_OBJECT={'type':'object','additionalProperties':True}
STRING={'type':'string'}
ARRAY={'type':'array','items':ANY_OBJECT}
RECEIPT=obj({'operation_id':STRING,'already_applied':{'type':'boolean'},'paths':{'type':'array','items':STRING},'commit':obj({'committed':{'type':'boolean'},'rev':STRING},['committed','rev']),'proposal_ids':{'type':'array','items':STRING},'review_id':STRING},['operation_id','already_applied','paths','commit','proposal_ids'])
LOCAL_TOKEN_BUDGET=obj({
    'used_24h':{'type':'integer','minimum':0},
    'limit_24h':{'type':'integer','minimum':0,'description':'Local rolling 24-hour token cap; 0 means unlimited. Usage is still recorded.'},
    'scope':{'type':'string','const':'local_rolling_24h'},
    'provider_balance_checked':{'type':'boolean','const':False},
},['used_24h','limit_24h','scope','provider_balance_checked'])
OPERATIONAL_FAILURES={'type':'object','additionalProperties':{'type':'integer','minimum':0}}
ATTENTION_FIELDS={key:{'type':'integer','minimum':0} for key in ('owner_action_required','autonomous_pending','retained_unverified','delivery_action_required','delivery_reconciled','recovery_failures')}
REVIEW_INVENTORY=obj({
    **{key:{'type':'integer','minimum':0} for key in ('unresolved_inbox_entries','unresolved_with_pending_job','unresolved_without_pending_job','resolved_inbox_entries')},
    'unverified_claims':{'type':'null'},
    'claim_inventory_status':{'const':'not_measured'},
    'external_work_authorization_assessed':{'const':False},
    'notice':STRING,
}, ['unresolved_inbox_entries','unresolved_with_pending_job','unresolved_without_pending_job','resolved_inbox_entries','unverified_claims','claim_inventory_status','external_work_authorization_assessed','notice'])
TRIAGE_OUTPUT_SCHEMAS={
    'list_projects':obj({'projects':ARRAY,'catalog_sha256':STRING,'warnings':{'type':'array','items':STRING},'next_cursor':STRING,'total':{'type':'integer'}},['projects','catalog_sha256','warnings','next_cursor']),
    'register_project':obj({'project':ANY_OBJECT,'operation':RECEIPT},['project','operation']),
    'preview_triage':obj({'proposals':ARRAY,'next_cursor':STRING,'snapshot_sha256':STRING,'scope_resolution':ANY_OBJECT,'owner_decisions':obj({'read_only':{'type':'boolean','const':True},'total_decisions':{'type':'integer','minimum':0},'groups':ARRAY,'complete':{'type':'boolean'},'max_decisions_per_group':{'type':'integer','minimum':1,'maximum':20},'snapshot_sha256':STRING,'total_groups':{'type':'integer','minimum':0},'remaining_groups':{'type':'integer','minimum':0},'max_groups':{'type':'integer','const':20}},['read_only','total_decisions','groups','complete','max_decisions_per_group'])},['proposals','next_cursor','snapshot_sha256']),
    'apply_triage':RECEIPT,
    'triage_status':obj({'review_inventory':REVIEW_INVENTORY,**ATTENTION_FIELDS,'last_attention_recovery':{'type':['object','null']},'enabled':{'type':'boolean'},'mode':STRING,'provider':STRING,'model':STRING,'policy_version':STRING,'queue_depth':{'type':'integer'},'oldest_job_age_seconds':{'type':'integer'},'pending_verification':{'type':'integer','description':'Number of pending_review jobs; not a count of unverified claims or all unresolved inbox entries.'},'job':{'type':['object','null']},'next_due_utc':STRING,'last_review':{'type':['object','null']},'validation':{'type':['object','null']},'delivery_errors':{'type':'integer'},'configuration_error':STRING,'local_token_budget':LOCAL_TOKEN_BUDGET,'operational_failures':OPERATIONAL_FAILURES},['enabled','mode','provider','model','policy_version','queue_depth','oldest_job_age_seconds','pending_verification','next_due_utc','delivery_errors'])}
