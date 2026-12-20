"""Deduplicated operational verification and explicit owner retry."""
from .project_catalog import canonical_json,sha256

def notify_failure(vault,store,job,token,reason):
    generation=store.get_state('retry_generation:'+job['job_id'],0)
    key=sha256(canonical_json([job['job_id'],reason,generation]).encode())
    proposal={'proposal_id':key,'job_id':job['job_id'],'operational_job_id':job['job_id'],
        'action':'operational_review','title':'Triage operation: '+reason,'path':job['path'],
        'review_id':'','source_hashes':{},'candidate_hashes':{},'citations':[],
        'model':vault.triage_config.model,'policy_version':vault.triage_config.policy_version,
        'active':False,'eligible':False,'reasons':[reason],
        'recovery':'Correct the local provider configuration or failure, then Retry this job. No memory facts are changed.'}
    store.put_proposals(job['job_id'],token,[proposal])
    with store.transaction() as db:
        db.execute('UPDATE proposals SET active=0 WHERE proposal_id=?',(key,))

def retry_operation(store,proposal,operation_id):
    jid=proposal['operational_job_id']
    with store.transaction() as db:
        marker='retry_receipt:'+operation_id
        if db.execute('SELECT 1 FROM state WHERE key=?',(marker,)).fetchone():return
        generation=store.get_state('retry_generation:'+jid,0)+1
        db.execute('INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',('retry_generation:'+jid,canonical_json(generation)))
        db.execute('INSERT INTO state(key,value) VALUES(?,?)',(marker,'true'))
        db.execute("UPDATE jobs SET state='ready',not_before=0,lease_until=0,lease_token='' WHERE job_id=? AND state IN ('pending_review','suspended','completed')",(jid,))
        db.execute("DELETE FROM state WHERE key LIKE ?",('request_failures:'+jid+':%',))
