#!/usr/bin/env python3
"""Bounded question-grouping probe. Never substitutes for full-corpus verification."""
import argparse
from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import env_file, vault_root
from scripts.analyze_source_relationships import digest, answer, only_claim_text_differs, score
from scripts.eval_scope_temporal import immutable
from scripts.eval_split_verification import once, write_json
from scripts.drain_embedding_queue import load_env_file
from second_brain_mcp.project_catalog import sha256
from second_brain_mcp.read_verification import _evaluate, enabled
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.verification_context import VerificationContext


def freeze(analysis, manifest, *, count=12):
    if analysis['source_manifest_digest']!=digest(manifest) or not 1<=count<=12:
        raise ValueError('invalid_origin_or_probe_size')
    group=next(g for g in analysis['polarity_pairs'] if g['case_pair']==['S03','S04'])
    # Select by path hash, never by original scores or observed improvement.
    paths=sorted({r['path'] for r in group['exact_pairs']},key=lambda p:sha256(p.encode()))[:count]
    if len(paths)!=count:raise ValueError('insufficient_exact_silent_pairs')
    cases={c['id']:c['plans']['scope_time_v3'] for c in manifest['cases']}
    tasks={c:{t['targets'][0]:t for t in plan['tasks'][1:]} for c,plan in cases.items()}
    rows={(r['case_id'],r['path']):r for r in analysis['rows']}
    requests=[]
    for index,path in enumerate(paths):
        if not only_claim_text_differs(tasks['S03'][path],tasks['S04'][path]):
            raise ValueError('context_is_not_exact')
        # Balance both claim and arm order, instead of evaluating all one arm first.
        for case in (['S03','S04'] if index%2==0 else ['S04','S03']):
            row=rows[case,path]
            if row['consensus'][0]!='silent' or any(v[0]!='silent' for v in row['reviewer_labels']):
                raise ValueError('not_independently_silent')
            original=tasks[case][path];model=cases[case]['model']
            if original['id']!=digest({k:v for k,v in dict(state=original['state'],questions=original['questions'],model=model).items()}):
                raise ValueError('original_request_changed')
            for arm in (['exact_repeat','relation_only'] if (index+(case=='S04'))%2==0 else ['relation_only','exact_repeat']):
                request=deepcopy(original)
                if arm=='relation_only':request['questions']={'relation':request['questions']['relation']}
                request.update(model=model,arm=arm,case_id=case,path=path,original_id=original['id'],
                               original_result=row['scope_time_v3'])
                request['id']=digest({k:request[k] for k in ('state','questions','model')})
                requests.append(request)
    frozen={'protocol':'source-relation-grouping-probe-v1','production_eligible':False,
        'origin_analysis_digest':digest(analysis),'origin_manifest_digest':digest(manifest),
        'selected_paths':paths,'selection':'First 12 SHA256(path) ordered exact-context S03/S04 pairs independently labeled silent; no score selection.',
        'hypotheses':['Question grouping may change relationship confidence.',
            'Claim wording/polarity may influence target-only judgments despite identical non-opposing target evidence.',
            'An exact repeat estimates one-run variability; it does not estimate a distribution.'],
        'thresholds':analysis['thresholds'],'requests':requests,
        'limits':{'max_requests':len(requests),'attempts_per_request':1},
        'limitations':['Diagnostic sample, not a reduced verification corpus or held-out calibration.',
            'All original request evidence is retained. Original full-corpus failures remain unchanged.',
            'No claim acceptance or production activation is permitted from this probe.']}
    frozen['fingerprint']=digest(frozen)
    return frozen


def run(frozen, output, attempt):
    if frozen['fingerprint']!=digest({k:v for k,v in frozen.items() if k!='fingerprint'}):
        raise ValueError('frozen_probe_changed')
    rows=[];receipts=[]
    for task in frozen['requests']:
        folder=output/task['arm'];folder.mkdir(exist_ok=True)
        receipt=once(folder/(task['id']+'.json'),task['id'],lambda:attempt(task))
        actual=answer({'model':task['model']},task,{task['id']:receipt},'relation')
        rows.append({k:task[k] for k in ('case_id','path','arm','original_id','original_result')} |
                    {'expected':'compatible','actual':actual,'failure':receipt.get('failure',''),
                     'cache_hit':receipt.get('cache_hit',False),'request_sha256':task['id']})
        receipts.append(receipt)
    totals={'attempts':len(receipts),'missing_or_invalid':sum(r['actual'] is None for r in rows),
        'cache_hits':sum(r['cache_hit'] for r in rows),
        'reported_input_tokens':sum(r['result']['usage']['input_tokens'] for r in receipts if r.get('result')),
        'elapsed_request_seconds':sum(r.get('elapsed_seconds',0) for r in receipts)}
    metrics={f'{case}/{arm}':score([r for r in rows if r['case_id']==case and r['arm']==arm])
             for case in ['S03','S04'] for arm in ['exact_repeat','relation_only']}
    return {'fingerprint':frozen['fingerprint'],'production_eligible':False,'totals':totals,'metrics':metrics,'rows':rows}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--analysis',type=Path,required=True);p.add_argument('--manifest',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--live',action='store_true')
    p.add_argument('--root',type=Path,default=vault_root())
    p.add_argument('--env-file',type=Path,default=env_file())
    a=p.parse_args();read=lambda path:json.loads(path.read_text())
    frozen=freeze(read(a.analysis),read(a.manifest))
    frozen['implementation_sha256']=sha256(Path(__file__).read_bytes())
    frozen['fingerprint']=digest({k:v for k,v in frozen.items() if k!='fingerprint'})
    a.output.mkdir(exist_ok=True,mode=0o700)
    immutable(a.output/'manifest.json',frozen)
    if not a.live:
        print(json.dumps({'fingerprint':frozen['fingerprint'],'requests':len(frozen['requests'])}));return
    load_env_file(a.env_file);config=TriageConfig.from_environment()
    context=VerificationContext(a.root,config,None,lambda:nullcontext(0))
    if not enabled(context) or not config.credential_fingerprint or any(t['model']!=config.model for t in frozen['requests']):
        raise ValueError('configured_verification_unavailable_or_model_changed')
    store=TriageStore(context.root)
    def attempt(task):
        start=time.monotonic()
        # Distinct namespace forces this predeclared repeat to make its own call.
        raw,hit,failure=_evaluate(context,store,task['state'],task['questions'],
            'source_relation_probe:'+frozen['fingerprint']+':'+task['arm']+':'+task['id'],True)
        return {'request_sha256':task['id'],'result':raw,'cache_hit':hit,'failure':failure,
                'elapsed_seconds':time.monotonic()-start}
    result=run(frozen,a.output,attempt)
    write_json(a.output/'results.json',result)
    print(json.dumps({'totals':result['totals'],'metrics':result['metrics']}))


if __name__=='__main__':main()
