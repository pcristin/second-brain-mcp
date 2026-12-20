#!/usr/bin/env python3
"""Frozen paired full-corpus evaluation with strictly read-only offline replay."""
import argparse
from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
import sys
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import env_file, vault_root
from second_brain_mcp import assertion_verification as candidate
from second_brain_mcp.verification_focus import bind_plan
from second_brain_mcp.typesafe_client import TypeSafeError
from second_brain_mcp.read_verification import enabled, _evaluate
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.verification_context import VerificationContext
from scripts.probe_assertion_context import check_fingerprint
from scripts.eval_scope_temporal import immutable
from scripts.eval_split_verification import once, write_json, implementation_hashes, metrics
from scripts.drain_embedding_queue import load_env_file


def freeze(origin, reused=None):
    check_fingerprint(origin);cases=[]
    ids=[c['id'] for c in origin['cases']]
    if not ids or len(set(ids))!=len(ids):raise ValueError('invalid_cases')
    for case in origin['cases']:
        base=case['plan'];check_fingerprint(base);bound=bind_plan(base)
        if bound['hashes']!=base['hashes'] or bound['tasks'][0]!=base['tasks'][0]:
            raise ValueError('evidence_or_support_changed')
        cases.append({'id':case['id'],'expected':case['expected'],'split':'observed_diagnostic',
                      'plans':{'exact_repeat':deepcopy(base),'bound':bound}})
    allowed={t['id'] for c in cases for p in c['plans'].values() for t in p['tasks']}
    reused=deepcopy(reused or {})
    if set(reused)-allowed:raise ValueError('unrelated_reuse')
    frozen={'protocol':'full-question-binding-v1','origin_sha256':candidate.digest(origin),
        'production_eligible':False,'cases':cases,'reused_receipts':reused,
        'thresholds':{'confidence':.95,'selected_probability':.95},
        'implementation_hashes':implementation_hashes()|{
            'scripts/eval_verification_focus.py':candidate.sha256(Path(__file__).read_bytes())},
        'limitations':['Observed cases, not fresh holdout labels or calibration.',
            'Complete original state, corpus, positive support request and raw gates remain unchanged.',
            'Frozen probe receipts, including failures, are reused; no retry until pass.',
            'Partial or invalid results never count as complete coverage or useful abstentions.']}
    frozen['fingerprint']=candidate.digest(frozen)
    return frozen


def evaluate(frozen, output, attempt, *, replay=False):
    check_fingerprint(frozen);folder=output/'receipts'
    if not replay:folder.mkdir(parents=True,exist_ok=True)
    rows=[];all_receipts={};valid=set();reused=set();missing=set()
    for index,case in enumerate(frozen['cases']):
        arms=list(case['plans'])
        if index%2:arms.reverse()
        for arm in arms:
            plan=case['plans'][arm];check_fingerprint(plan);receipts={}
            def collect(tasks):
                for t in tasks:
                    path=folder/(t['id']+'.json')
                    if replay:
                        if not path.exists():missing.add(t['id']);continue
                        r=json.loads(path.read_text())
                    else:
                        def call():
                            ref=frozen['reused_receipts'].get(t['id'])
                            if ref:
                                p=Path(ref['path'])
                                if candidate.sha256(p.read_bytes())!=ref['sha256']:
                                    raise ValueError('reused_receipt_changed')
                                return json.loads(p.read_text())|{'reused_from':ref['path']}
                            if t.get('blocked'):
                                return {'request_sha256':t['id'],'failure':'context_unavailable'}
                            return attempt(plan,t)
                        r=once(path,t['id'],call)
                    receipts[t['id']]=r
                    if r.get('reused_from'):reused.add(t['id'])
                    try:candidate.answers(plan,t,receipts);valid.add(t['id'])
                    except (KeyError,ValueError,TypeError,AttributeError,TypeSafeError):pass
            collect(plan['tasks']);derived=candidate.followups(plan,receipts)
            if not replay:immutable(output/(case['id']+'-'+arm+'-followups.json'),derived)
            collect(derived);result=candidate.summarize(plan,receipts);all_receipts.update(receipts)
            rows.append({'id':case['id'],'split':case['split'],'expected':case['expected'],
                         'arm':arm,'result':result,'requests':list(receipts)})
            if not replay:
                print(json.dumps({'case':case['id'],'arm':arm,'usable':result['usable'],
                    'coverage':result['coverage'],'blockers':len(result['blockers'])}),flush=True)
                write_json(output/'progress.json',{'rows':rows})
    return {'fingerprint':frozen['fingerprint'],'production_eligible':False,'rows':rows,'metrics':metrics(rows),
        'totals':{'unique_receipts':len(all_receipts),'missing_receipts':len(missing),
            'valid_responses':len(valid),'missing_or_invalid':len(all_receipts)-len(valid)+len(missing),
            'reused_receipts':len(reused),'new_attempts':len(all_receipts)-len(reused),
            'new_reported_input_tokens_valid_responses':sum(all_receipts[k]['result']['usage']['input_tokens'] for k in valid-reused),
            'new_elapsed_request_seconds':sum(r.get('elapsed_seconds',0) for k,r in all_receipts.items() if k not in reused),
            'new_cache_hits':sum(bool(r.get('cache_hit')) for k,r in all_receipts.items() if k not in reused)}}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--origin',type=Path);parser.add_argument('--reuse',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    modes=parser.add_mutually_exclusive_group();modes.add_argument('--live',action='store_true');modes.add_argument('--replay',action='store_true')
    parser.add_argument('--root',type=Path,default=vault_root())
    parser.add_argument('--env-file',type=Path,default=env_file())
    args=parser.parse_args();read=lambda p:json.loads(p.read_text())
    if args.replay:
        frozen=read(args.output/'manifest.json')
        result=evaluate(frozen,args.output,None,replay=True)
        if (args.output/'results.json').exists() and result!=read(args.output/'results.json'):
            raise ValueError('replay_mismatch')
        print(json.dumps({'totals':result['totals'],'metrics':result['metrics']}));return
    if not args.origin:raise ValueError('origin_required')
    frozen=freeze(read(args.origin),read(args.reuse) if args.reuse else None)
    args.output.mkdir(parents=True,exist_ok=True,mode=0o700);immutable(args.output/'manifest.json',frozen)
    if not args.live:
        print(json.dumps({'cases':len(frozen['cases']),'reused_receipts':len(frozen['reused_receipts']),
            'requests':sum(len(p['tasks']) for c in frozen['cases'] for p in c['plans'].values())}));return
    load_env_file(args.env_file);config=TriageConfig.from_environment()
    context=VerificationContext(args.root,config,None,lambda:nullcontext(0))
    if not enabled(context) or not config.credential_fingerprint or any(p['model']!=config.model for c in frozen['cases'] for p in c['plans'].values()):
        raise ValueError('configured_verification_unavailable_or_model_changed')
    store=TriageStore(context.root)
    def attempt(plan,t):
        started=time.monotonic()
        raw,hit,failure=_evaluate(context,store,t['state'],t['questions'],
            'binding_full:'+frozen['fingerprint']+':'+t['id'],True)
        return {'request_sha256':t['id'],'result':raw,'failure':failure,'cache_hit':hit,
                'elapsed_seconds':time.monotonic()-started}
    result=evaluate(frozen,args.output,attempt);write_json(args.output/'results.json',result)
    print(json.dumps({'totals':result['totals'],'metrics':result['metrics']}))


if __name__=='__main__':main()
