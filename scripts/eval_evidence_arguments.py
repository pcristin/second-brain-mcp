#!/usr/bin/env python3
"""Frozen full-inventory attribute evaluation with one attempt and offline audit."""
import argparse
from contextlib import nullcontext
import fcntl
import json
import math
import os
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import env_file, vault_root
from second_brain_mcp import evidence_arguments as verifier
from second_brain_mcp import reasoning_eval_transport as transport
from second_brain_mcp.assertion_verification import digest
from second_brain_mcp.project_catalog import sha256
from scripts.drain_embedding_queue import load_env_file
from scripts.eval_reasoning_verifier import accounting
from scripts.eval_source_relationships import rescreen
from scripts.eval_scope_temporal import immutable
from scripts.eval_split_verification import write_json


def implementations():
    root=Path(__file__).resolve().parents[1]
    names=['scripts/eval_evidence_arguments.py','second_brain_mcp/evidence_arguments.py',
           'second_brain_mcp/source_spans.py','second_brain_mcp/claim_attributes.py',
           'second_brain_mcp/source_relationships.py','second_brain_mcp/reasoning_verifier.py',
           'second_brain_mcp/reasoning_eval_transport.py','scripts/eval_reasoning_verifier.py',
           'scripts/eval_source_relationships.py','scripts/drain_embedding_queue.py',
           'scripts/eval_scope_temporal.py','scripts/eval_split_verification.py',
           'second_brain_mcp/assertion_verification.py','second_brain_mcp/project_catalog.py',
           'second_brain_mcp/triage_evidence.py','second_brain_mcp/frontmatter.py',
           'second_brain_mcp/memory_capture.py']
    return {name:sha256((root/name).read_bytes()) for name in names}


def freeze(packet, *, arms=None, ledger=None):
    arms=list(verifier.ARMS) if arms is None else arms
    if (not isinstance(arms,list) or not arms or len(arms)!=len(set(arms))
            or not set(arms)<=set(verifier.ARMS)):
        raise ValueError('invalid_arms')
    cases=packet['cases']
    ids=[case['id'] for case in cases]
    if not cases or len(ids)!=len(set(ids)):raise ValueError('invalid_cases')
    value={'protocol':'evidence-argument-evaluation-v1','packet':packet,'arms':arms,
        'requests':[verifier.build_request(c,a) for c in cases for a in arms],
        'implementation_hashes':implementations(),
        'ledger_path':str(Path(ledger).resolve()) if ledger is not None else None,
        'production_eligible':False}
    return value|{'fingerprint':digest(value)}


def run(manifest, ledger, attempt, *, budget=20.0, budget_ceiling=20.0,
        allow_new=True, preflight=None, progress=None):
    if freeze(manifest['packet'],arms=manifest['arms'],ledger=manifest['ledger_path'])!=manifest:
        raise ValueError('manifest_or_implementation_changed')
    if (manifest['ledger_path'] is not None and str(ledger.resolve())!=manifest['ledger_path']
            or allow_new and manifest['ledger_path'] is None):
        raise ValueError('ledger_binding_required')
    if (not math.isfinite(budget_ceiling) or not 0<budget_ceiling<=35
            or not math.isfinite(budget) or not 0<budget<=budget_ceiling):
        raise ValueError('invalid_budget')
    if allow_new:ledger.mkdir(parents=True,exist_ok=True,mode=0o700)
    rows=[];stop=''
    lock_path=ledger/'run.lock'
    for req in manifest['requests']:
        path=ledger/(req['id']+'.json');new=False;receipt=None
        # Offline audit never creates a file, reservation or lock.
        lock_ctx=(lock_path.open('a') if allow_new else
                  lock_path.open('r') if lock_path.exists() else nullcontext())
        with lock_ctx as lock:
            if lock is not None:fcntl.flock(lock,fcntl.LOCK_EX if allow_new else fcntl.LOCK_SH)
            if path.exists():
                receipt=json.loads(path.read_text())
            elif allow_new and not stop:
                if preflight:preflight(req)
                totals=accounting(ledger);reservation=transport.reserve(req['payload'])
                if totals['reported_usd']+totals['reserved_unknown_usd']+reservation>budget:
                    stop='budget_reservation_limit'
                else:
                    receipt={'request_sha256':req['id'],'reservation_usd':reservation,
                             'failure':'attempt_interrupted'}
                    with path.open('x') as handle:
                        json.dump(receipt,handle);handle.flush();os.fsync(handle.fileno())
                    new=True
        if new:
            try:response=attempt(req)
            except Exception:response={'result':None,'failure':'attempt_exception'}
            receipt=response|{'request_sha256':req['id'],'reservation_usd':reservation}
            with lock_path.open('a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX);write_json(path,receipt)
            if receipt.get('failure'):stop='provider_failure'
        if receipt is not None:
            if receipt.get('request_sha256')!=req['id']:raise ValueError('receipt_identity_mismatch')
            assessed=verifier.assess(req,receipt)
        else:
            assessed={'contract_valid':False,'production_eligible':False,'judgment':None,
                      'failure':'not_attempted'}
        row={'id':req['case']['id'],'arm':req['arm'],'request_sha256':req['id'],
             'assessment':assessed,'failure':receipt.get('failure','') if receipt else 'not_attempted',
             'elapsed_seconds':receipt.get('elapsed_seconds') if receipt else None}
        rows.append(row)
        if progress:progress(row)
    with lock_path.open('r') if lock_path.exists() else nullcontext() as lock:
        if lock is not None:fcntl.flock(lock,fcntl.LOCK_SH)
        totals=accounting(ledger)
    return {'fingerprint':manifest['fingerprint'],'rows':rows,'accounting':totals,
            'stop_reason':stop,'production_eligible':False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--packet',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--ledger',type=Path,required=True)
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument('--live',action='store_true');modes.add_argument('--replay',action='store_true')
    parser.add_argument('--budget',type=float,default=20)
    parser.add_argument('--budget-ceiling',type=float,default=20)
    parser.add_argument('--vault-root',type=Path,default=vault_root())
    parser.add_argument('--env-file',type=Path,default=env_file())
    args=parser.parse_args()
    if args.output.resolve().is_relative_to(args.ledger.resolve()):
        raise ValueError('output_must_be_outside_ledger')
    manifest=freeze(json.loads(args.packet.read_text()),ledger=args.ledger)
    args.output.mkdir(parents=True,exist_ok=True,mode=0o700)
    immutable(args.output/'manifest.json',manifest)
    if not args.live and not args.replay:
        print(json.dumps({'requests':len(manifest['requests']),'fingerprint':manifest['fingerprint']}));return
    if args.live:
        load_env_file(args.env_file);key=os.environ.get('OPENAI_API_KEY','').strip()
        if not key:raise ValueError('existing_credential_unavailable')
    def attempt(req):
        if not args.live:raise AssertionError('network_forbidden')
        return transport.send(req['payload'],key)
    def progress(row):
        print(json.dumps({k:row[k] for k in ('id','arm','failure')}|
              {'valid':row['assessment']['contract_valid']}),flush=True)
    result=run(manifest,args.ledger,attempt,budget=args.budget,budget_ceiling=args.budget_ceiling,
               allow_new=args.live,preflight=lambda req:rescreen(req,args.vault_root),progress=progress)
    write_json(args.output/('results.json' if args.live else 'replay.json'),result)
    print(json.dumps({'accounting':result['accounting'],'stop_reason':result['stop_reason']}))


if __name__=='__main__':main()
