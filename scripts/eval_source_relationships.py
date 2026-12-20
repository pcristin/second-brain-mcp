#!/usr/bin/env python3
"""Frozen full-context source checks, bounded concurrent calls, no production writes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import math
import os
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import env_file, vault_root
from second_brain_mcp import source_relationships as v
from second_brain_mcp import reasoning_eval_transport as transport
from second_brain_mcp.assertion_verification import digest
from second_brain_mcp.project_catalog import sha256
from scripts.drain_embedding_queue import load_env_file
from scripts.eval_reasoning_verifier import accounting,rescreen_current_privacy
from scripts.eval_scope_temporal import immutable
from scripts.eval_split_verification import write_json


def implementations():
    root=Path(__file__).resolve().parents[1]
    names=['scripts/eval_source_relationships.py','second_brain_mcp/source_relationships.py',
           'second_brain_mcp/reasoning_verifier.py','second_brain_mcp/reasoning_eval_transport.py',
           'scripts/eval_reasoning_verifier.py']
    return {name:sha256((root/name).read_bytes()) for name in names}


def freeze(packet, *, arms=None, batch_size=v.BATCH_SIZE):
    arms=['baseline','checks'] if arms is None else arms
    cases=packet['cases'];ids=[c['id'] for c in cases]
    if not cases or len(ids)!=len(set(ids)):raise ValueError('invalid_cases')
    if (not isinstance(arms,list) or not arms or len(set(arms))!=len(arms) or
        not set(arms)<={'baseline','checks'}):raise ValueError('invalid_arms')
    if type(batch_size) is not int or not 1<=batch_size<=v.BATCH_SIZE:raise ValueError('invalid_batch_size')
    requests=[]
    for case in cases:
        if not isinstance(case.get('documents'),list) or not case['documents']:
            raise ValueError('empty_or_invalid_inventory')
        sources=[d['id'] for d in case['documents']]
        for arm in arms:
            requests.extend(v.build_request(case,sources[i:i+batch_size],arm)
                            for i in range(0,len(sources),batch_size))
    value={'protocol':'source-relationship-evaluation-v1','packet':packet,'arms':arms,
        'batch_size':batch_size,'requests':requests,'implementation_hashes':implementations(),
        'production_eligible':False}
    return value|{'fingerprint':digest(value)}


def aggregate(manifest,rows):
    by_id={r['request_sha256']:r for r in rows};cases=[]
    for case in manifest['packet']['cases']:
        required=[d['id'] for d in case['documents']]
        for arm in manifest['arms']:
            found={};failed=[]
            for req in manifest['requests']:
                if req['case']['id']!=case['id'] or req['arm']!=arm:continue
                assessment=by_id[req['id']]['assessment']
                if not assessment['contract_valid']:
                    failed.append(req['id']);continue
                for row in assessment['relationships']:
                    if row['id'] in found:raise ValueError('duplicate_source_result')
                    found[row['id']]=row
            missing=[i for i in required if i not in found]
            complete=not missing and not failed
            labels={r['relationship'] for r in found.values()};judgment=None
            if complete:
                judgment=('contradicted' if 'conflicts' in labels else 'insufficient'
                          if 'unresolved' in labels else 'supported' if 'supports' in labels else 'insufficient')
            cases.append({'id':case['id'],'arm':arm,'complete':complete,'judgment':judgment,
                'relationships':[found[i] for i in required if i in found],
                'missing_source_ids':missing,'failed_request_ids':failed,'production_eligible':False})
    return cases


def run(manifest,ledger,attempt,*,budget=20.0,budget_ceiling=20.0,workers=2,allow_new=True,preflight=None,progress=None):
    rebuilt=freeze(manifest['packet'],arms=manifest['arms'],batch_size=manifest['batch_size'])
    if rebuilt!=manifest:raise ValueError('manifest_or_implementation_changed')
    if (not math.isfinite(budget_ceiling) or not 0<budget_ceiling<=25 or
        not math.isfinite(budget) or not 0<budget<=budget_ceiling):
        raise ValueError('invalid_budget')
    if type(workers) is not int or not 1<=workers<=2:raise ValueError('invalid_workers')
    ledger.mkdir(parents=True,exist_ok=True,mode=0o700)

    def one(req):
        path=ledger/(req['id']+'.json');new=False
        with (ledger/'run.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            if path.exists():receipt=json.loads(path.read_text())
            else:
                if not allow_new:raise ValueError('missing_receipt_no_network_in_replay')
                if preflight:preflight(req)
                spent=accounting(ledger);reservation=transport.reserve(req['payload'])
                if spent['reported_usd']+spent['reserved_unknown_usd']+reservation>budget:
                    raise ValueError('evaluation_budget_exhausted')
                receipt={'request_sha256':req['id'],'reservation_usd':reservation,'failure':'attempt_interrupted'}
                with path.open('x') as handle:
                    json.dump(receipt,handle);handle.flush();os.fsync(handle.fileno())
                new=True
        if new:
            # Reservation survives exceptions/interruption; never retry automatically.
            try:response=attempt(req)
            except Exception:response={'result':None,'failure':'attempt_exception'}
            receipt=response|{'request_sha256':req['id'],'reservation_usd':reservation}
            with (ledger/'run.lock').open('a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX);write_json(path,receipt)
        if receipt['request_sha256']!=req['id']:raise ValueError('receipt_identity_mismatch')
        assessment=v.assess(req,receipt)
        row={'id':req['case']['id'],'arm':req['arm'],'targets':req['targets'],
             'request_sha256':req['id'],'assessment':assessment,
             'failure':receipt.get('failure',''),'elapsed_seconds':receipt.get('elapsed_seconds',0)}
        if progress:progress(row)
        return row

    with ThreadPoolExecutor(max_workers=workers) as executor:
        rows=list(executor.map(one,manifest['requests']))
    with (ledger/'run.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX);totals=accounting(ledger)
    return {'fingerprint':manifest['fingerprint'],'rows':rows,'cases':aggregate(manifest,rows),
            'accounting':totals,'production_eligible':False}


def rescreen(request,root):
    docs=request['case']['documents']
    if any('path' in d for d in docs):rescreen_current_privacy(request,root)
    elif any(d['privacy']!='public' for d in docs):raise ValueError('real_source_path_required')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--ledger',type=Path,required=True)
    parser.add_argument('--live',action='store_true');parser.add_argument('--replay',action='store_true')
    parser.add_argument('--budget',type=float,default=20)
    parser.add_argument('--budget-ceiling',type=float,default=20,
        help='Explicitly authorized ceiling, at most $25; default remains $20.')
    parser.add_argument('--workers',type=int,default=2)
    parser.add_argument('--vault-root',type=Path,default=vault_root())
    parser.add_argument('--env-file',type=Path,default=env_file())
    args=parser.parse_args()
    if args.live and args.replay:raise ValueError('choose_live_or_replay')
    manifest=freeze(json.loads(args.cases.read_text()))
    args.output.mkdir(parents=True,exist_ok=True,mode=0o700)
    immutable(args.output/'manifest.json',manifest)
    if not args.live and not args.replay:
        print(json.dumps({'requests':len(manifest['requests']),'fingerprint':manifest['fingerprint']}));return
    if args.live:
        load_env_file(args.env_file);key=os.environ.get('OPENAI_API_KEY','').strip()
        if not key:raise ValueError('existing_credential_unavailable')
    def attempt(req):
        if args.replay:raise AssertionError('network_forbidden')
        return transport.send(req['payload'],key)
    def progress(row):
        print(json.dumps({'case':row['id'],'arm':row['arm'],
            'targets':len(row['targets']),'valid':row['assessment']['contract_valid'],
            'failure':row['failure']}),flush=True)
    result=run(manifest,args.ledger,attempt,budget=args.budget,budget_ceiling=args.budget_ceiling,workers=args.workers,
        allow_new=not args.replay,preflight=lambda req:rescreen(req,args.vault_root),progress=progress)
    write_json(args.output/('replay.json' if args.replay else 'results.json'),result)
    print(json.dumps(result['accounting']))


if __name__=='__main__':main()
