"""Resident fair passage worker; provider requests never hold the vault mutation lock."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone,timedelta
import json
import random
import socket
import uuid
from .triage_evidence import build_triage_bundle
from .triage_policy import classify_bundle,evaluate_eligibility,build_proposals
from .triage_apply import apply_triage_proposals,automatic_operation_id,materialize_triage_review
from .triage_review import seed_backlog
from .project_catalog import canonical_json,sha256
from .typesafe_client import TypeSafeError
from .triage_review_selection import needs_owner_review,context_check_pending

class TriageWorker:
    def __init__(self,vault,store,client,config,*,clock=None,wake_source=None):
        self.vault,self.store,self.client,self.config=vault,store,client,config
        self.clock=clock or (lambda:datetime.now(timezone.utc));self.wake_source=wake_source
        self.worker_id=uuid.uuid4().hex;self.slot=0
        self.config_reader=None
        self.lanes=('fresh','fresh','fresh','retry','backlog')

    def run_once(self):
        from .triage_health import record_worker_heartbeat
        result = self._run_once()
        record_worker_heartbeat(self.vault.root)
        return result

    def _admit_jobs(self,limit):
        self._refresh_config()
        config=self.vault.triage_config;now=self.clock()
        if not config.enabled:return []
        self.store.configure_budget(config.token_budget,now)
        auth=self.store.get_state('auth_suspended')
        if auth is not None:
            if auth.get('fingerprint')==config.credential_fingerprint:return []
            with self.store.transaction() as db:db.execute("UPDATE jobs SET state='ready',not_before=0 WHERE state='suspended'")
            self.store.set_state('auth_suspended',None)
        jobs=[]
        for _ in range(min(limit,config.concurrency)):
            lane=self.lanes[self.slot%5];self.slot+=1
            selected=self.store.lease(now=now,worker_id=self.worker_id,limit=1,lane=lane)
            if not selected:selected=self.store.lease(now=now,worker_id=self.worker_id,limit=1)
            if not selected:
                # The fallback already checked every lane at this instant.
                break
            jobs.extend(selected)
        return jobs

    def _reconcile(self):
        # Continue bounded startup reconciliation independently of the retrospective timer.
        cursor=self.store.get_state('worker_reconcile_cursor','')
        reconciled=seed_backlog(self.vault,self.store,cursor=cursor,limit=25)
        self.store.set_state('worker_reconcile_cursor',reconciled['next_cursor'])
        from .triage_health import record_worker_heartbeat
        record_worker_heartbeat(self.vault.root)
        from .capture_taxonomy import process_capture_taxonomy
        process_capture_taxonomy(self.vault,self.store,self.client,self.clock)

    def _run_once(self):
        jobs=self._admit_jobs(self.vault.triage_config.concurrency)
        client=self._classification_client()
        with ThreadPoolExecutor(max_workers=self.vault.triage_config.concurrency) as pool:
            results=list(pool.map(lambda job:self._process(job,client=client),jobs))
        self._reconcile()
        state='idle' if not jobs else 'processed'
        if not self.vault.triage_config.enabled:state='disabled'
        elif not jobs and self.store.get_state('auth_suspended'):state='auth_suspended'
        return {'state':state,'processed':len(jobs),'results':results}

    def _classification_client(self):
        from .triage_batching import BatchingClient
        if self.vault.triage_config.batch_size<=1:return None
        return BatchingClient(lambda:self.client,max_records=self.vault.triage_config.batch_size)

    def _process(self,job,*,client=None):
        token=job['lease_token'];jid=job['job_id'];now=self.clock()
        try:
            bundle=build_triage_bundle(self.vault,job['path'],review_id=job.get('review_id',''))
            if any(bundle[k]!=job[k] for k in ('input_fingerprint','catalog_sha256','model','policy_version')):
                return self.store.finish(jid,token,state='invalidated',reason='changed_input')['state']
            if bundle['reasons']:
                return self.store.finish(jid,token,state='skipped',reason=','.join(bundle['reasons']))['state']
            # Candidate/request changes invalidate checkpoints even if the source identity is unchanged.
            self.store.renew(jid,token,now)
            current_key=next((r['request_key'] for r in bundle['requests'] if r['request_key'] not in job['passage_results']),'')
            result=classify_bundle(client or self.client,bundle,reserve_request=lambda rid,tokens:self.store.reserve(rid,tokens,self.clock()),settle_request=self.store.settle,completed_passages=job['passage_results'],max_requests=1)
            self.store.save_progress(jid,token,result['passage_results'])
            self._refresh_config()
            if not self.vault.triage_config.enabled:
                return self.store.finish(jid,token,state='deferred',reason='disabled',not_before=self.clock()+timedelta(seconds=5))['state']
            fresh=build_triage_bundle(self.vault,job['path'],review_id=job.get('review_id',''))
            if any(fresh[k]!=bundle[k] for k in ('source_hashes','candidate_fingerprints','catalog_sha256','input_fingerprint','model','policy_version')):
                self.store.finish(jid,token,state='invalidated',reason='changed_input');seed_backlog(self.vault,self.store,limit=500);return 'invalidated'
            if not result['complete']:
                budget_blocked=len(result['passage_results'])==len(job['passage_results'])
                return self.store.finish(jid,token,state='deferred' if budget_blocked else 'ready',reason='budget' if budget_blocked else 'passage_remaining',not_before=self.store.next_budget_time(self.clock()) if budget_blocked else None)['state']
            bundle=fresh
            decision=result['decision'];eligibility=evaluate_eligibility(decision,bundle,self.store.get_state('validation',{}))
            proposals=build_proposals(job,bundle,decision,eligibility)
            from .triage_owner_judgment import assess_owner_judgments
            if not assess_owner_judgments(bundle,proposals,self.store,self.client,self.clock()):
                return self.store.finish(jid,token,state='deferred',reason='budget',not_before=self.store.next_budget_time(self.clock()))['state']
            self._refresh_config()
            if not self.vault.triage_config.enabled:
                return self.store.finish(jid,token,state='deferred',reason='disabled',not_before=self.clock()+timedelta(seconds=5))['state']
            self.store.renew(jid,token,self.clock())
            refreshed=build_triage_bundle(self.vault,job['path'],review_id=job.get('review_id',''))
            if any(refreshed[k]!=bundle[k] for k in ('source_hashes','candidate_fingerprints','catalog_sha256','input_fingerprint','model','policy_version')):
                return self.store.finish(jid,token,state='invalidated',reason='changed_input')['state']
            ids=self.store.put_proposals(jid,token,proposals)
            eligible=[p for p in proposals if p['eligible'] and p['action'] in {'classify','taxonomy','membership'} and not p['path'].startswith('reviews/')]
            duplicates=[p for p in proposals if p['eligible'] and p['action']=='exact_duplicate' and p.get('review_id')]
            if duplicates and all(p['eligible'] for p in proposals):eligible+=duplicates
            if job.get('review_id'):
                bound=[p['proposal_id'] for p in proposals if p in eligible or needs_owner_review(p,self.store) or (self.vault.triage_config.mode=='preview' and p['eligible'])]
                if bound:materialize_triage_review(self.vault,bound,jid)
            applied=[]
            if self.vault.triage_config.mode=='automatic':
                for offset in range(0,len(eligible),5):
                    self.store.renew(jid,token,self.clock())
                    selected=[p['proposal_id'] for p in eligible[offset:offset+5]]
                    receipt=apply_triage_proposals(self.vault,selected,automatic_operation_id(selected),mode='automatic',lease=(jid,token))
                    self.store.set_state('applied:'+jid,receipt);applied+=selected
            remaining=[p for p in proposals if p['proposal_id'] not in applied]
            retained=[p for p in remaining if needs_owner_review(p,self.store) or context_check_pending(p,self.store) or (self.vault.triage_config.mode=='preview' and p['eligible'])]
            with self.store.transaction() as db:
                for p in remaining:
                    if p not in retained:db.execute('UPDATE proposals SET active=0 WHERE proposal_id=?',(p['proposal_id'],))
            remaining=retained
            owner_remaining=[p for p in remaining if needs_owner_review(p,self.store) or (self.vault.triage_config.mode=='preview' and p['eligible'])]
            if owner_remaining:
                self.store.renew(jid,token,self.clock())
                materialize_triage_review(self.vault,[p['proposal_id'] for p in owner_remaining],jid)
            unresolved=False
            if job.get('review_id'):
                from .triage_evidence import exact_review_block
                try:exact_review_block((self.vault.root/'reviews/inbox.md').read_text(),job['review_id']);unresolved=True
                except (OSError,ValueError):pass
            state='pending_review' if remaining or unresolved else 'completed'
            return self.store.finish(jid,token,state=state,decision=decision)['state']
        except TypeSafeError as error:
            if error.detail:
                self.store.set_state('provider_validation_failure:'+jid,{'reason':error.detail,'recorded_at':self.clock().isoformat()})
            if error.code in {'auth','not_configured'}:
                self.store.set_state('auth_suspended',{'fingerprint':self.vault.triage_config.credential_fingerprint})
                self._notify_failure(job,token,error.code)
                return self.store.finish(jid,token,state='suspended',reason=error.code)['state']
            key='request_failures:'+jid+':'+locals().get('current_key','')
            failures=self.store.get_state(key,0)+1;self.store.set_state(key,failures)
            if failures>=3 or error.code=='redirect':
                self._notify_failure(job,token,'provider_'+error.code)
                return self.store.finish(jid,token,state='deferred',reason='provider_'+error.code,not_before=self.clock()+timedelta(hours=1))['state']
            delay=max(error.retry_after_seconds or 0,30*2**(failures-1)+random.uniform(0,5))
            reason='provider_invalid_response' if error.code=='invalid_response' else error.code
            return self.store.finish(jid,token,state='retry',reason=reason,not_before=self.clock()+timedelta(seconds=delay))['state']
        except (ValueError,OSError,UnicodeError) as error:
            # Never put exception prose (possibly archive text) into status or logs.
            reason=str(error) if isinstance(error,ValueError) and str(error) in {'stale_source','stale_candidate','stale_catalog','changed_input','stale_policy','stale_review','uncommitted_evidence','triage_disabled'} else 'local_processing_failed'
            if not (reason.startswith('stale_') or reason in {'changed_input','uncommitted_evidence'}):self._notify_failure(job,token,reason)
            try:return self.store.finish(jid,token,state='invalidated' if reason.startswith('stale_') or reason in {'changed_input','uncommitted_evidence'} else 'deferred',reason=reason,not_before=self.clock()+timedelta(hours=1))['state']
            except ValueError:return 'lease_lost'

    def _notify_failure(self,job,token,reason):
        from .triage_failures import notify_failure
        try:notify_failure(self.vault,self.store,job,token,reason)
        except (ValueError,OSError):pass  # Job status remains the fallback on local I/O failure.

    def _refresh_config(self):
        if self.config_reader:
            config=self.config_reader()
            if config.credential_fingerprint!=self.vault.triage_config.credential_fingerprint:
                from .typesafe_client import TypeSafeHttpClient
                self.client=TypeSafeHttpClient(model=config.model)
            object.__setattr__(self.vault,'triage_config',config)

    def run_forever(self):
        from threading import Event
        from .triage_batching import run_slots
        self._refresh_config()
        client=self._classification_client()
        def run(idle_wait):
            run_slots(self._admit_jobs,lambda job:self._process(job,client=client),
                      self._reconcile,Event(),max_workers=self.vault.triage_config.concurrency,
                      idle_wait=idle_wait)
        if self.wake_source:
            return run(lambda:self.wake_source.wait(1))
        path=self.vault.root/'.second-brain-state/triage-wake.sock'
        path.unlink(missing_ok=True)
        with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as listener:
            listener.bind(str(path));path.chmod(0o600);listener.settimeout(1)
            def idle_wait():
                try:listener.recv(64)
                except socket.timeout:pass
            try:run(idle_wait)
            finally:path.unlink(missing_ok=True)
