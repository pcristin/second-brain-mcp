#!/usr/bin/env python3
"""Freeze explicit assertion candidate before blind labels; preserve all failures."""
import argparse
from contextlib import nullcontext
import json
from pathlib import Path
import sys
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import env_file, vault_root
from second_brain_mcp import assertion_verification as candidate, scope_temporal as baseline
from second_brain_mcp.assertion_verification import digest
from second_brain_mcp.project_catalog import sha256
from second_brain_mcp.read_verification import _evaluate, enabled
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.verification_context import VerificationContext
from second_brain_mcp.typesafe_client import TypeSafeError
from scripts.drain_embedding_queue import load_env_file
from scripts.eval_natural_counterevidence import _labels
from scripts.eval_scope_temporal import immutable
from scripts.eval_split_verification import once, metrics, write_json, implementation_hashes


def code_hashes():
    root=Path(__file__).resolve().parents[1]
    return {**implementation_hashes(),**{name:sha256((root/name).read_bytes()) for name in
            ['scripts/eval_assertion_verification.py','scripts/eval_natural_counterevidence.py','scripts/eval_scope_temporal.py']}}


def prelabel(packet, frames):
    if packet.get('packet_sha256')!=digest({k:v for k,v in packet.items() if k!='packet_sha256'}):
        raise ValueError('packet_changed')
    ids=[c['id'] for c in packet['cases']]
    if not ids or len(set(ids))!=len(ids) or set(frames)!=set(ids):raise ValueError('invalid_case_frames')
    plans={}
    for case in packet['cases']:
        args=dict(documents=packet['documents'],claim=case['claim'],query=case['query'],as_of=packet['as_of'],model='jev-1.13.0')
        plans[case['id']]={'scope_time_v3':baseline.build_plan(**args),
                           'assertion_v4':candidate.build_plan(**args,comparison=frames[case['id']])}
    return {'packet_sha256':packet['packet_sha256'],'frames_sha256':digest(frames),'plans':plans,
            'implementation_hashes':code_hashes()}


def freeze(packet, frames, pre, reviewers):
    if pre!=prelabel(packet,frames):raise ValueError('candidate_changed_since_blinding')
    labels=_labels(packet,reviewers);docs={d['path']:d for d in packet['documents']}
    for reviewer in reviewers:
        for case in reviewer['cases']:
            evidence=case.get('evidence',[])
            if not evidence:raise ValueError('missing_exact_evidence')
            for e in evidence:
                if (e.get('path') not in case['evidence_paths'] or not isinstance(e.get('quote'),str) or
                    not e['quote'].strip() or e['quote'] not in docs[e['path']]['text']):
                    raise ValueError('invalid_label_quote')
    cases=[];disagreements=[]
    for case in packet['cases']:
        pair=[review[case['id']] for review in labels];agree=pair[0]['label']==pair[1]['label']
        if not agree:disagreements.append(case['id'])
        cases.append({'id':case['id'],'split':'independent_model_labels','plans':pre['plans'][case['id']],
            'expected':pair[0]['label']=='supported' if agree else None,'independent_labels':pair})
    frozen={'packet_sha256':packet['packet_sha256'],'prelabel_sha256':digest(pre),'labels_sha256':digest(reviewers),
        'frames_sha256':digest(frames),'cases':cases,'implementation_hashes':pre['implementation_hashes'],
        'production_eligible':False,'snapshot_mode':'immutable_historical',
        'label_summary':{'cases':len(cases),'agreed':len(cases)-len(disagreements),'disagreements':disagreements},
        'limitations':packet.get('limitations',[])+['Two blinded AI reviewers, not human ground truth.',
            'Label disagreements remain unscored; incomplete responses are not useful semantic abstentions.',
            'Lossless paragraph spans are candidate assertion units, not independently verified atomic propositions.']}
    frozen['fingerprint']=digest(frozen)
    return frozen


def evaluate(frozen, output, attempt):
    if frozen['fingerprint']!=digest({k:v for k,v in frozen.items() if k!='fingerprint'}):raise ValueError('manifest_changed')
    folder=output/'receipts';folder.mkdir(exist_ok=True)
    rows=[];all_receipts={};valid_receipts=set()
    for index,case in enumerate(frozen['cases']):
        arms=list(case['plans'])
        if index%2:arms.reverse()
        for arm in arms:
            plan=case['plans'][arm];receipts={}
            def collect(tasks):
                for task in tasks:
                    def call():
                        if task.get('blocked'):return {'request_sha256':task['id'],'failure':'context_unavailable','local_blockers':task['blocked']}
                        return attempt(plan,task)
                    receipts[task['id']]=once(folder/(task['id']+'.json'),task['id'],call)
                    try:
                        candidate.answers(plan,task,receipts)
                        valid_receipts.add(task['id'])
                    except (KeyError,ValueError,TypeError,AttributeError,TypeSafeError):pass
            collect(plan['tasks'])
            if arm=='assertion_v4':
                derived=candidate.followups(plan,receipts)
                immutable(output/(case['id']+'-followups.json'),derived)
                collect(derived)
                result=candidate.summarize(plan,receipts)
            else:result=baseline.summarize(plan,receipts)
            all_receipts.update(receipts)
            rows.append({'id':case['id'],'split':case['split'],'expected':case['expected'],
                         'arm':arm,'result':result,'requests':list(receipts)})
            print(json.dumps({'case':case['id'],'arm':arm,'usable':result['usable'],
                              'coverage':result['coverage'],'blockers':len(result['blockers'])}),flush=True)
            write_json(output/'progress.json',{'rows':rows,'metrics':metrics(rows)})
    return {'fingerprint':frozen['fingerprint'],'production_eligible':False,'rows':rows,'metrics':metrics(rows),
        'label_summary':frozen['label_summary'],'totals':{'unique_attempts':len(all_receipts),
            'valid_responses':len(valid_receipts),
            'missing_or_invalid':len(all_receipts)-len(valid_receipts),
            'reported_input_tokens_valid_responses':sum(all_receipts[k]['result']['usage']['input_tokens'] for k in valid_receipts),
            'elapsed_request_seconds':sum(r.get('elapsed_seconds',0) for r in all_receipts.values()),
            'cache_hits':sum(bool(r.get('cache_hit')) for r in all_receipts.values())}}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--packet',type=Path,required=True);p.add_argument('--frames',type=Path,required=True)
    p.add_argument('--prelabel',type=Path,required=True);p.add_argument('--labels',nargs=2,type=Path)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--live',action='store_true')
    p.add_argument('--root',type=Path,default=vault_root())
    p.add_argument('--env-file',type=Path,default=env_file())
    a=p.parse_args();read=lambda path:json.loads(path.read_text());a.output.mkdir(exist_ok=True,parents=True,mode=0o700)
    if not a.labels:
        if a.live:raise ValueError('labels_required_before_calls')
        pre=prelabel(read(a.packet),read(a.frames));immutable(a.prelabel,pre)
        print(json.dumps({'prelabel':str(a.prelabel),'base_requests':sum(len(p['tasks']) for c in pre['plans'].values() for p in c.values())}));return
    frozen=freeze(read(a.packet),read(a.frames),read(a.prelabel),[read(path) for path in a.labels])
    immutable(a.output/'manifest.json',frozen)
    if not a.live:print(json.dumps(frozen['label_summary']));return
    load_env_file(a.env_file);config=TriageConfig.from_environment()
    context=VerificationContext(a.root,config,None,lambda:nullcontext(0))
    if not enabled(context) or not config.credential_fingerprint or config.model!='jev-1.13.0':
        raise ValueError('configured_verification_unavailable')
    store=TriageStore(context.root)
    def attempt(plan,task):
        started=time.monotonic()
        raw,hit,failure=_evaluate(context,store,task['state'],task['questions'],
            'assertion_eval:'+frozen['fingerprint']+':'+task['id'],True)
        return {'request_sha256':task['id'],'result':raw,'failure':failure,'cache_hit':hit,
                'elapsed_seconds':time.monotonic()-started}
    result=evaluate(frozen,a.output,attempt);write_json(a.output/'results.json',result)
    print(json.dumps({'totals':result['totals'],'metrics':result['metrics']}))


if __name__=='__main__':main()
