"""Durable save intents, activated only by verified Git persistence receipts."""
from __future__ import annotations
from .recall_diagnostics import measure_write_step
import re
import os
import socket
import subprocess
from pathlib import Path
from .project_catalog import load_project_catalog, sha256
from .triage_evidence import build_triage_bundle,exact_review_block,safe_evidence_path,triage_inputs
from .triage_store import TriageStore
from .reviews import review_items,review_provenance

_EXCLUDED = {'private_input', 'sensitive_input', 'protected_content', 'project_definition'}


class CommitReceipt(dict):
    """Keep classification outside the existing serialized commit contract."""
    def __init__(self,commit,classification=None):
        super().__init__(commit)
        self.classification=classification


def enabled(vault):
    return bool(vault.triage_config and vault.triage_config.enabled)


def git_bytes(root,args):
    result=subprocess.run(['git',*args],cwd=root,capture_output=True,check=False)
    return result.stdout if result.returncode==0 else None


def head_revision(root):
    value=git_bytes(root,['rev-parse','HEAD'])
    return value.decode().strip() if value else ''


def _committed(root,source_hashes,revision,baseline=''):
    if not re.fullmatch('[0-9a-f]{7,40}',revision or ''):return False
    if baseline and git_bytes(root,['merge-base','--is-ancestor',baseline,revision]) is None:return False
    for path,digest in source_hashes.items():
        if path.startswith('raw/sources/'):
            try: raw=safe_evidence_path(root,path).read_bytes()
            except (ValueError,OSError):return False
        else:
            raw=git_bytes(root,['show',revision+':'+path])
        if raw is None or sha256(raw)!=digest:return False
    return True


def _new_reviews(vault,baseline):
    path='reviews/inbox.md'
    if not (vault.root/path).is_file():return []
    before=git_bytes(vault.root,['show',baseline+':'+path]) if baseline else b''
    old_ids={x['review_id'] for x in review_items((before or b'').decode(errors='replace'),default_status='unresolved')}
    return [x for x in review_items((vault.root/path).read_text(),default_status='unresolved') if x['review_id'] not in old_ids and x['status']=='unresolved']


@measure_write_step("triage_prepare")
def stage_saved_inputs(vault,paths:list[str],*,baseline_rev:str,origin:str='user',review_ids:dict[str,list[str]]|None=None,classification_revision:str='')->list[dict]:
    if not isinstance(classification_revision,str) or len(classification_revision)>128:raise ValueError('invalid_classification_revision')
    if not enabled(vault) or origin=='triage':return []
    store=TriageStore(vault.root);intents=[]
    paths=list(dict.fromkeys(paths))
    reviews=_new_reviews(vault,baseline_rev) if 'reviews/inbox.md' in paths else []
    bindings={};review_jobs=[]
    for item in reviews:
        block=exact_review_block((vault.root/'reviews/inbox.md').read_text(),item['review_id'])
        provenance=review_provenance(block)
        summaries=[p for p in provenance.get('sources',[]) if isinstance(p,str) and p.startswith('wiki/sources/') and p in paths]
        if len(summaries)==1:
            bindings[summaries[0]]=item['review_id']
        else:review_jobs.append(item['review_id'])
    if review_ids:
        review_jobs.extend(review_ids.get('reviews/inbox.md',[]))
    selections=[(p,bindings.get(p,'')) for p in paths if p.startswith('wiki/') and p.endswith('.md') and not p.endswith('/index.md') and p!='wiki/log.md']
    selections.extend(('reviews/inbox.md',rid) for rid in dict.fromkeys(review_jobs))
    for path,rid in selections:
        # A source summary uses its retained archive, but does not classify the review boilerplate.
        bundle=build_triage_bundle(vault,path,review_id=rid if path.startswith('reviews/') else '')
        blocked = [r for r in bundle['reasons'] if r in _EXCLUDED or r == 'index_or_log']
        if blocked:
            intents.append({'state':'skipped','reason':blocked[0],'path':path});continue
        job={k:bundle[k] for k in ('path','byte_sha256','input_fingerprint','catalog_sha256','model','policy_version','raw_path','source_hashes','candidate_hashes','candidate_fingerprints')}
        job.update(review_id=rid,privacy=bundle['metadata'].get('privacy','personal'),lane='fresh')
        if classification_revision:job['classification_revision']=classification_revision
        if job['raw_path']:
            # The canonical summary is the Git receipt for retained, ignored archive bytes.
            raw_file=safe_evidence_path(vault.root,job['raw_path'])
            with raw_file.open('rb') as handle:os.fsync(handle.fileno())
            descriptor=os.open(raw_file.parent,os.O_RDONLY|getattr(os,'O_DIRECTORY',0))
            try:os.fsync(descriptor)
            finally:os.close(descriptor)
        intents.append(store.prepare(job,baseline_rev=baseline_rev))
    return intents


@measure_write_step("triage_activate")
def activate_saved_inputs(vault,intents:list[dict],commit:dict)->dict:
    if not enabled(vault):return {}
    if any(j.get('stage_error') for j in intents):return {'status':'unavailable','reason':'queue_unavailable'}
    jobs=[j for j in intents if j.get('job_id')]
    if not jobs:return {'status':'skipped','reason':next((j.get('reason','') for j in intents),'no_eligible_input')}
    if not commit.get('committed'):return {'status':'unavailable','reason':'persistence_unverified'}
    store=TriageStore(vault.root)
    for job in jobs:
        if not _committed(vault.root,job['source_hashes'],commit.get('rev',''),job.get('baseline_rev','')):
            return {'status':'unavailable','reason':'persistence_unverified'}
        store.activate(job['job_id'],commit['rev'])
    wake_triage_worker(vault.root)
    return {'status':'queued','job_id':jobs[0]['job_id']}


def commit_with_triage(vault,paths,message):
    if not enabled(vault):return vault._git_commit_without_triage(paths,message)
    baseline=head_revision(vault.root)
    try:intents=stage_saved_inputs(vault,paths,baseline_rev=baseline)
    except Exception:intents=[{'stage_error':True}]
    commit=vault._git_commit_without_triage(paths,message)
    try:receipt=activate_saved_inputs(vault,intents,commit)
    except Exception:receipt={'status':'unavailable','reason':'queue_unavailable'}
    return CommitReceipt(commit,receipt)


def with_classification(result:dict)->dict:
    for field in ('commit','review_commit','memory_commit'):
        receipt=getattr(result.get(field),'classification',None)
        if receipt:
            return {**result,'classification':receipt}
    return result


def duplicate_classification(vault,result:dict)->dict:
    if not enabled(vault):return result
    try:
        bundle=build_triage_bundle(vault,result['path'])
        jobs=TriageStore(vault.root).jobs(path=result['path'])
        matching=[j for j in jobs if j['path']==result['path'] and j['input_fingerprint']==bundle['input_fingerprint'] and j['catalog_sha256']==bundle['catalog_sha256']]
        if matching:
            job=matching[-1]
            receipt={'status':'skipped' if job['state'] in {'completed','skipped'} else 'queued','job_id':job['job_id']}
        else:receipt={'status':'unavailable','reason':'reconciliation_pending'}
    except Exception:receipt={'status':'unavailable','reason':'queue_unavailable'}
    return {**result,'classification':receipt}


def reconcile_saved_inputs(vault,*,cursor:str='',limit:int=500)->dict:
    if not enabled(vault):return {'examined':0,'activated':0,'next_cursor':''}
    store=TriageStore(vault.root);head=head_revision(vault.root)
    activated=0
    for job in store.jobs(['awaiting_commit']):
        if _committed(vault.root,job.get('source_hashes',{}),head,job.get('baseline_rev','')):
            store.activate(job['job_id'],head);activated+=1
        # Unproven intents remain non-leaseable: the saving transaction may still
        # be between preparation and commit. Only a persistence receipt activates.
    from .triage_snapshot import wiki_metadata
    snapshot = wiki_metadata(vault.root)
    candidates = [path for path in snapshot if not path.endswith('/index.md') and path != 'wiki/log.md']
    review_path=vault.root/'reviews/inbox.md'; review_bindings={}
    if review_path.is_file():
        review_text=review_path.read_text()
        for item in review_items(review_text,default_status='unresolved'):
            if item['status']!='unresolved':continue
            owned=store.get_state('materialized_review:'+item['review_id'])
            if owned:
                manifest_path='raw/memory-operations/'+owned['operation_id']+'/manifest.json'
                manifest=vault.root/manifest_path
                if manifest.is_file() and _committed(vault.root,{manifest_path:sha256(manifest.read_bytes())},head):continue
            try:
                block=exact_review_block(review_text,item['review_id'])
                summaries=[p for p in review_provenance(block).get('sources',[]) if isinstance(p,str) and p.startswith('wiki/sources/')]
                if len(summaries)==1:review_bindings[summaries[0]]=item['review_id']
                else:candidates.append('reviews/inbox.md#'+item['review_id'])
            except (ValueError,TypeError):continue
    candidates=sorted(p for p in candidates if p>cursor)
    processed=candidates[:limit]
    catalog = None
    with store.reconciliation_lookup() as (known, read_owned):
        for selection in processed:
            path, separator, selector = selection.partition('#')
            rid = selector if separator else review_bindings.get(path, '')
            try:
                # Bind both reads to a Git receipt before following archive pointers.
                record = snapshot.get(path)
                digest = record['sha256'] if record else sha256(safe_evidence_path(vault.root, path).read_bytes())
                if not _committed(vault.root, {path: digest}, head):
                    continue
                if catalog is None:
                    catalog = load_project_catalog(vault.root, snapshot=snapshot)
                # Batch metadata is only a hint to avoid redoing existing jobs.
                # A new job always takes fresh evidence and proves persistence.
                inputs = triage_inputs(vault, path, review_id=rid, expected_digest=digest,
                                       snapshot=snapshot, catalog=catalog, owned=read_owned)
                if _EXCLUDED.intersection(inputs['reasons']) or known(inputs):
                    continue
                bundle = build_triage_bundle(vault, path, review_id=rid, expected_digest=digest)
                if _EXCLUDED.intersection(bundle['reasons']):
                    continue
                if not _committed(vault.root, bundle['source_hashes'], head):
                    continue
                job = {k: bundle[k] for k in ('path', 'byte_sha256', 'input_fingerprint', 'catalog_sha256',
                                             'model', 'policy_version', 'raw_path', 'source_hashes',
                                             'candidate_hashes', 'candidate_fingerprints')}
                job.update(review_id=rid, privacy=bundle['metadata'].get('privacy','personal'), lane='backlog')
                intent = store.prepare(job, baseline_rev=head)
                # A concurrent save can win the INSERT. Its own baseline and
                # sources must be proven by intent recovery before activation.
                if (intent['state'] == 'awaiting_commit' and intent['baseline_rev'] == head
                        and intent['source_hashes'] == bundle['source_hashes']):
                    store.activate(intent['job_id'], head)
                    activated += 1
            except (OSError, ValueError, UnicodeError):
                continue
    if activated:wake_triage_worker(vault.root)
    return {'examined':len(processed),'activated':activated,'next_cursor':processed[-1] if processed and len(candidates)>limit else ''}


def wake_triage_worker(root:Path)->None:
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as wake:
            wake.settimeout(.05);wake.sendto(b'wake',str(root/'.second-brain-state/triage-wake.sock'))
    except OSError:pass
