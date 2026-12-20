#!/usr/bin/env python3
"""One-variable diagnostics with exact repeats; never a claim acceptance gate."""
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
from second_brain_mcp.assertion_verification import digest
from second_brain_mcp.project_catalog import sha256
from second_brain_mcp.read_verification import _evaluate, enabled
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.verification_context import VerificationContext
from second_brain_mcp.typesafe_client import TypeSafeError
from second_brain_mcp.triage_evidence import sensitive_text
from scripts.drain_embedding_queue import load_env_file
from scripts.eval_scope_temporal import immutable
from scripts.eval_split_verification import once, write_json, implementation_hashes


def check_fingerprint(value):
    if value['fingerprint']!=digest({k:v for k,v in value.items() if k!='fingerprint'}):
        raise ValueError('manifest_changed')


def grouped_tasks(originals,model):
    base=originals[0];path=base['targets'][0]
    target=next(d for d in base['state']['sources'] if d['path']==path)
    old=[s for t in originals for s in t['state']['assertion_spans']]
    if ''.join(s['text'] for s in old)!=target['text']:
        raise ValueError('original_span_coverage_incomplete')
    units=candidate.context_spans(target['text']);result=[]
    for start in range(0,len(units),candidate.BATCH):
        batch=units[start:start+candidate.BATCH];state=deepcopy(base['state'])
        state['assertion_spans']=batch
        questions={f"relation_{s['id']}":candidate.relation_question(path,s['id']) for s in batch}
        result.append(candidate.task(base,state,questions,'assertions',model))
    return result


def freeze(origin, controls, *, count=12):
    check_fingerprint(origin)
    if not 1<=count<=12 or set(controls)!={c['id'] for c in origin['cases']}:
        raise ValueError('invalid_probe_size_or_controls')
    requests=[];selected={}
    def add(tasks,model,case,experiment,arm,expected):
        for t in tasks:
            if t.get('blocked'):raise ValueError('blocked_probe_context')
            requests.append(deepcopy(t)|dict(model=model,case_id=case,experiment=experiment,
                                            arm=arm,expected=expected))
    for index,c in enumerate(origin['cases']):
        plan=c['plans']['assertion_v4'];check_fingerprint(plan);model=plan['model']
        frame=next(t for t in plan['tasks'] if t['phase']=='framing')
        control=controls[c['id']]
        if (not isinstance(control,dict) or set(control)!={'attribute','value'} or
            any(not isinstance(v,str) or not v.strip() or len(v)>2000 for v in control.values()) or
            sensitive_text(json.dumps(control)) or control==frame['state']['comparison']):
            raise ValueError('invalid_negative_control')
        for expected in ('faithful','unfaithful'):
            state=deepcopy(frame['state'])
            if expected=='unfaithful':state['comparison']=control
            arms=['exact_repeat','clarified'] if index%2==0 else ['clarified','exact_repeat']
            for arm in arms:
                questions=frame['questions'] if arm=='exact_repeat' else candidate.clarified_frame_question()
                t=candidate.task(frame,state,questions,'framing',model)
                add([t],model,c['id'],'framing',arm,expected)
        if c['id'] not in ('A03','A05'):continue
        by_path={}
        for t in plan['tasks']:
            if t['phase']=='assertions':by_path.setdefault(t['targets'][0],[]).append(t)
        paths=sorted(by_path,key=lambda p:sha256(p.encode()))[:count]
        if len(paths)!=count:raise ValueError('insufficient_sources')
        selected[c['id']]=paths
        for i,path in enumerate(paths):
            originals=by_path[path]
            arms={'exact_repeat':originals,'grouped':grouped_tasks(originals,model)}
            order=list(arms) if (index+i)%2==0 else list(reversed(arms))
            for arm in order:add(arms[arm],model,c['id'],'grouping',arm,None)
    result={'protocol':'assertion-context-diagnostic-v1','production_eligible':False,
        'origin_sha256':digest(origin),'controls_sha256':digest(controls),
        'selected_paths':selected,'selection':'First SHA256(path) ordered full source tasks, never score-selected.',
        'requests':requests,'implementation_hashes':implementation_hashes()|
            {'scripts/probe_assertion_context.py':sha256(Path(__file__).read_bytes())},
        'limitations':['Observed diagnostic cases, not fresh holdouts or independent framing labels.',
            'Framing controls are investigator-authored; original case truth labels do not label framing fidelity.',
            'One attempt per arm estimates neither calibration nor a repeat-score distribution.',
            'Grouping sample cannot establish full-corpus verification or permit any claim acceptance.'],
        'thresholds':{'confidence':.95,'selected_probability':.95}}
    result['fingerprint']=digest(result)
    return result


def run(frozen,output,attempt):
    check_fingerprint(frozen);rows=[];receipts={};valid=set()
    for t in frozen['requests']:
        folder=output/t['experiment']/t['arm'];folder.mkdir(parents=True,exist_ok=True)
        key=(t['experiment'],t['arm'],t['id'])
        receipt=once(folder/(t['id']+'.json'),t['id'],lambda:attempt(t))
        receipts[key]=receipt
        try:
            answers=candidate.answers({'model':t['model']},t,{t['id']:receipt});valid.add(key)
        except (KeyError,ValueError,TypeError,AttributeError,TypeSafeError):answers=None
        rows.append({k:t[k] for k in ('case_id','experiment','arm','expected','targets')}|
                    {'request_sha256':t['id'],'answers':answers,'failure':receipt.get('failure','')})
    totals={'unique_attempts':len(receipts),'valid_responses':len(valid),'missing_or_invalid':len(receipts)-len(valid),
        'reported_input_tokens_valid_responses':sum(receipts[k]['result']['usage']['input_tokens'] for k in valid),
        'elapsed_request_seconds':sum(r.get('elapsed_seconds',0) for r in receipts.values()),
        'cache_hits':sum(bool(r.get('cache_hit')) for r in receipts.values())}
    return {'fingerprint':frozen['fingerprint'],'production_eligible':False,'totals':totals,'rows':rows}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--origin',type=Path,required=True);parser.add_argument('--controls',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--live',action='store_true')
    parser.add_argument('--root',type=Path,default=vault_root())
    parser.add_argument('--env-file',type=Path,default=env_file())
    args=parser.parse_args();read=lambda p:json.loads(p.read_text())
    frozen=freeze(read(args.origin),read(args.controls));args.output.mkdir(parents=True,exist_ok=True,mode=0o700)
    immutable(args.output/'manifest.json',frozen)
    if not args.live:
        print(json.dumps({'fingerprint':frozen['fingerprint'],'requests':len(frozen['requests'])}));return
    load_env_file(args.env_file);config=TriageConfig.from_environment()
    context=VerificationContext(args.root,config,None,lambda:nullcontext(0))
    if not enabled(context) or not config.credential_fingerprint or any(t['model']!=config.model for t in frozen['requests']):
        raise ValueError('configured_verification_unavailable_or_model_changed')
    store=TriageStore(context.root)
    def attempt(t):
        started=time.monotonic()
        raw,hit,failure=_evaluate(context,store,t['state'],t['questions'],
            'assertion_context_probe:'+frozen['fingerprint']+':'+t['experiment']+':'+t['arm']+':'+t['id'],True)
        return {'request_sha256':t['id'],'result':raw,'cache_hit':hit,'failure':failure,
                'elapsed_seconds':time.monotonic()-started}
    result=run(frozen,args.output,attempt);write_json(args.output/'results.json',result)
    print(json.dumps(result['totals']))


if __name__=='__main__':main()
