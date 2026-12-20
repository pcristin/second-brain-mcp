#!/usr/bin/env python3
"""Offline, read-only receipt audit, including interrupted and unattempted work."""
import argparse
from contextlib import nullcontext
import fcntl
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.eval_source_relationships import aggregate,freeze
from scripts.eval_reasoning_verifier import accounting
from scripts.eval_scope_temporal import immutable
from second_brain_mcp import source_relationships as verifier


def audit(manifest,ledger):
    """Never create attempts, retry providers, or infer missing request results."""
    rebuilt=freeze(manifest['packet'],arms=manifest['arms'],batch_size=manifest['batch_size'])
    if rebuilt!=manifest:raise ValueError('manifest_or_implementation_changed')
    if not ledger.is_dir():raise ValueError('ledger_missing')
    rows=[];attempted=[];unattempted=[]
    lock_path=ledger/'run.lock'
    with lock_path.open('r') if lock_path.exists() else nullcontext() as lock:
        if lock is not None:fcntl.flock(lock,fcntl.LOCK_SH)
        for req in manifest['requests']:
            path=ledger/(req['id']+'.json')
            if path.exists():
                receipt=json.loads(path.read_text())
                if receipt.get('request_sha256')!=req['id']:
                    raise ValueError('receipt_identity_mismatch')
                assessment=verifier.assess(req,receipt)
                attempted.append(req['id'])
            else:
                receipt={'failure':'not_attempted'}
                assessment={'contract_valid':False,'production_eligible':False,
                    'relationships':[],'failure':'not_attempted',
                    'coverage':{'complete':False,'context_sources':0,'target_sources':0}}
                unattempted.append(req['id'])
            rows.append({'id':req['case']['id'],'arm':req['arm'],'targets':req['targets'],
                'request_sha256':req['id'],'assessment':assessment,
                'failure':receipt.get('failure',''),'elapsed_seconds':receipt.get('elapsed_seconds',0)})
        totals=accounting(ledger)
    return {'fingerprint':manifest['fingerprint'],'rows':rows,'cases':aggregate(manifest,rows),
        'accounting':totals,'production_eligible':False,'audit_only':True,
        'attempted_request_ids':attempted,'unattempted_request_ids':unattempted}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--ledger',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.output.resolve().is_relative_to(args.ledger.resolve()):
        raise ValueError('audit_output_must_be_outside_ledger')
    result=audit(json.loads(args.manifest.read_text()),args.ledger)
    immutable(args.output,result)
    print(json.dumps({'attempted':len(result['attempted_request_ids']),
                      'unattempted':len(result['unattempted_request_ids']),
                      'complete_cases':sum(c['complete'] for c in result['cases'])}))


if __name__=='__main__':main()
