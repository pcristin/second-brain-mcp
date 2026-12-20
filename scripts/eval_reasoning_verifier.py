#!/usr/bin/env python3
"""One-attempt, budgeted shadow evaluation; no production verification writes."""
import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import env_file, vault_root
from second_brain_mcp import reasoning_verifier as v
from second_brain_mcp import reasoning_eval_transport as transport
from second_brain_mcp.assertion_verification import digest
from second_brain_mcp.project_catalog import sha256
from second_brain_mcp.frontmatter import parse_frontmatter
from second_brain_mcp.triage_evidence import safe_evidence_path
from scripts.drain_embedding_queue import load_env_file
from scripts.eval_scope_temporal import immutable
from scripts.eval_split_verification import write_json


def implementations():
    root=Path(__file__).resolve().parents[1]
    return {str(p.relative_to(root)):sha256(p.read_bytes()) for p in
        [Path(__file__),root/'second_brain_mcp/reasoning_verifier.py',
         root/'second_brain_mcp/reasoning_eval_transport.py']}


def freeze(packet):
    cases=packet['cases'];ids=[c['id'] for c in cases]
    if not cases or len(ids)!=len(set(ids)):raise ValueError('invalid_cases')
    value={'protocol':'reasoning-evaluation-v1','packet_sha256':digest(packet),
        'requests':[v.build_request(c) for c in cases],
        'implementation_hashes':implementations(),'production_eligible':False}
    return value | {'fingerprint':digest(value)}


def accounting(folder):
    result={'attempts':0,'reported_usd':0.0,'reserved_unknown_usd':0.0,
            'input_tokens':0,'output_tokens':0,'cached_input_tokens':0,'elapsed_seconds':0.0}
    for path in sorted(folder.glob('*.json')):
        receipt=json.loads(path.read_text());result['attempts']+=1
        reservation=receipt['reservation_usd']
        if type(reservation) not in (int,float) or not math.isfinite(reservation) or reservation<=0:
            raise ValueError('invalid_reservation')
        try:
            raw=receipt['result']
            if raw['model']!=v.MODEL:raise ValueError('unknown_model_price')
            usage=raw['usage'];price=transport.cost(usage)
        except (KeyError,ValueError,TypeError):result['reserved_unknown_usd']+=reservation
        else:
            result['reported_usd']+=price
            result['input_tokens']+=usage['input_tokens'];result['output_tokens']+=usage['output_tokens']
            result['cached_input_tokens']+=usage.get('input_tokens_details',{}).get('cached_tokens',0)
        result['elapsed_seconds']+=receipt.get('elapsed_seconds',0.0)
    return result


def run(manifest, ledger, attempt, *, budget=15.0, progress=None, allow_new=True, preflight=None):
    if manifest['fingerprint']!=digest({k:x for k,x in manifest.items() if k!='fingerprint'}):
        raise ValueError('manifest_changed')
    if manifest['implementation_hashes']!=implementations():raise ValueError('implementation_changed')
    if not math.isfinite(budget) or budget<=0:raise ValueError('invalid_budget')
    for req in manifest['requests']:
        if v.build_request(req['case'])!=req:raise ValueError('request_changed')
    ledger.mkdir(parents=True,exist_ok=True,mode=0o700);rows=[]
    with (ledger/'run.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        for req in manifest['requests']:
            path=ledger/(req['id']+'.json')
            if path.exists():
                receipt=json.loads(path.read_text())
            else:
                if not allow_new:raise ValueError('missing_receipt_no_network_in_replay')
                if preflight:preflight(req)
                spent=accounting(ledger);reservation=transport.reserve(req['payload'])
                if spent['reported_usd']+spent['reserved_unknown_usd']+reservation>budget:
                    raise ValueError('evaluation_budget_exhausted')
                marker={'request_sha256':req['id'],'reservation_usd':reservation,
                        'failure':'attempt_interrupted'}
                with path.open('x') as handle:
                    json.dump(marker,handle);handle.flush();os.fsync(handle.fileno())
                receipt=attempt(req) | {'request_sha256':req['id'],'reservation_usd':reservation}
                write_json(path,receipt)
            if receipt.get('request_sha256')!=req['id']:raise ValueError('receipt_identity_mismatch')
            assessment=v.assess(req,receipt)
            rows.append({'id':req['case']['id'],'request_sha256':req['id'],
                         'assessment':assessment,'failure':receipt.get('failure',''),
                         'elapsed_seconds':receipt.get('elapsed_seconds',0)})
            if progress:progress(req['case']['id'],assessment)
        totals=accounting(ledger)
    return {'fingerprint':manifest['fingerprint'],'rows':rows,'accounting':totals,
            'production_eligible':False}


def rescreen_current_privacy(request, root):
    for doc in request['case'].get('documents',[]):
        if 'path' not in doc:raise ValueError('live_real_source_path_required')
        path=safe_evidence_path(root,doc['path'])
        meta=parse_frontmatter(path.read_text()) or {}
        if meta.get('privacy') not in {'personal','public'}:
            raise ValueError('current_privacy_blocks_entire_corpus')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--ledger',type=Path,required=True)
    parser.add_argument('--live',action='store_true')
    parser.add_argument('--replay',action='store_true')
    parser.add_argument('--budget',type=float,default=15)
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
        if args.replay:raise ValueError('missing_receipt_no_network_in_replay')
        return transport.send(req['payload'],key)
    def progress(case,assessment):
        print(json.dumps({'case':case,'contract_valid':assessment['contract_valid'],
                          'candidate_judgment':assessment['candidate_judgment']}),flush=True)
    result=run(manifest,args.ledger,attempt,budget=args.budget,progress=progress,allow_new=not args.replay,
               preflight=lambda req:rescreen_current_privacy(req,args.vault_root))
    write_json(args.output/('replay.json' if args.replay else 'results.json'),result)
    print(json.dumps(result['accounting']))


if __name__=='__main__':main()
