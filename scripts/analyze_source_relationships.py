#!/usr/bin/env python3
"""Offline source-level label/receipt comparison; never changes acceptance."""
import argparse
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.project_catalog import canonical_json, sha256
from second_brain_mcp.read_verification import CONFIDENCE_FLOOR, PROBABILITY_FLOOR
from second_brain_mcp.typesafe_client import validate_result, TypeSafeError
from scripts.eval_scope_temporal import summarize

CODES=[{'agrees','opposes','silent','ambiguous'},{'same','different','unknown','na'},
       {'active','inactive','unknown','na'},{'clear','conflict','unresolved'}]
RELATION={'agrees':'compatible','silent':'compatible','opposes':'disagrees','ambiguous':'uncertain'}


def digest(value):
    return sha256(canonical_json(value).encode())


def labels(packet, reviewers):
    if packet.get('packet_sha256')!=digest({k:v for k,v in packet.items() if k!='packet_sha256'}):
        raise ValueError('packet_changed')
    docs={d['path']:d for d in packet['documents']}; ids={c['id'] for c in packet['cases']}
    if len(docs)!=len(packet['documents']) or len(ids)!=len(packet['cases']):
        raise ValueError('duplicate_case_or_source')
    if len(reviewers)!=2 or any(not isinstance(r.get('reviewer_id'),str) or not r['reviewer_id'].strip() for r in reviewers) or reviewers[0]['reviewer_id']==reviewers[1]['reviewer_id']:
        raise ValueError('two_distinct_reviewers_required')
    indexed=[]
    for review in reviewers:
        paths=review.get('reviewed_paths',[]); rows=review.get('documents',[])
        if (review.get('packet_sha256')!=packet['packet_sha256'] or len(paths)!=len(docs) or set(paths)!=set(docs)
                or len(rows)!=len(docs) or {r['path'] for r in rows}!=set(docs)):
            raise ValueError('incomplete_or_misbound_review')
        values={}
        for row in rows:
            path=row['path']; quote=row.get('quote')
            if not isinstance(quote,str) or not quote.strip() or quote not in docs[path]['text']:
                raise ValueError('invalid_target_quote')
            if not isinstance(row.get('rationale'),str) or not row['rationale'].strip() or set(row['labels'])!=ids:
                raise ValueError('incomplete_rationale_or_cases')
            evidence=row.get('evidence',[])
            if not isinstance(evidence,list):raise ValueError('invalid_evidence')
            evidenced=set()
            for e in evidence:
                case=e.get('case_id'); source=e.get('path'); text=e.get('quote')
                if (case not in ids or source not in packet['allowed_contexts'][case][path] or
                        source not in docs or not isinstance(text,str) or not text.strip() or text not in docs[source]['text']):
                    raise ValueError('evidence_not_exact_or_outside_context')
                evidenced.add(case)
            for case,value in row['labels'].items():
                if not isinstance(value,list) or len(value)!=4 or any(v not in allowed for v,allowed in zip(value,CODES)):
                    raise ValueError('invalid_relationship_label')
                if (value[0] in {'opposes','ambiguous'} or value[3]!='clear') and case not in evidenced:
                    raise ValueError('material_label_requires_evidence')
                values[case,path]=value
        indexed.append(values)
    return {key:{'reviewer_labels':[a,indexed[1][key]],
                 'consensus':[x if x==y else None for x,y in zip(a,indexed[1][key])],
                 'full_agreement':a==indexed[1][key]} for key,a in indexed[0].items()}


def above_gate(answer):
    return answer['confidence']>=CONFIDENCE_FLOOR and answer['selected_probability']>=PROBABILITY_FLOOR


def score(rows):
    out=Counter(cases=len(rows))
    for row in rows:
        expected,actual=row['expected'],row['actual']
        if expected is None:
            out['label_disagreements']+=1
            continue
        out['agreed_labels']+=1
        if actual is None:
            out['missing_or_invalid']+=1
            continue
        out['valid_results']+=1
        right=actual['judgment']==expected
        out[('correct' if right else 'wrong')+('_above_gate' if above_gate(actual) else '_below_gate')]+=1
    return {k:out[k] for k in ('cases','label_disagreements','agreed_labels','valid_results','missing_or_invalid',
                              'correct_above_gate','correct_below_gate','wrong_above_gate','wrong_below_gate')}


def only_claim_text_differs(left, right):
    a,b=deepcopy(left['state']),deepcopy(right['state'])
    for state in (a,b):
        for claim in state['claims']:claim['text']='<claim>'
    return a==b and left['questions']==right['questions']


def answer(plan, task, receipts, key):
    try:
        request=digest({'state':task['state'],'questions':task['questions'],'model':plan['model']})
        r=receipts[task['id']]
        if request!=task['id'] or r['request_sha256']!=request:raise ValueError('request_mismatch')
        raw=validate_result(r['result'],task['questions'],plan['model'])['answers'][key]
        return {'judgment':raw['choice'],'confidence':raw['confidence'],
                'selected_probability':raw['probabilities'][raw['choice']]}
    except (KeyError,TypeError,ValueError,AttributeError,TypeSafeError):
        return None


def validate_context(packet, manifest):
    docs={d['path']:d for d in packet['documents']}; cases={c['id']:c for c in packet['cases']}
    if manifest['packet_sha256']!=packet['source_packet_sha256'] or manifest['as_of']!=packet['as_of'] or {c['id'] for c in manifest['cases']}!=set(cases):
        raise ValueError('source_manifest_changed')
    hashes={p:d['sha256'] for p,d in docs.items()}
    for case in manifest['cases']:
        for arm,plan in case['plans'].items():
            if plan['fingerprint']!=digest({k:v for k,v in plan.items() if k!='fingerprint'}) or plan['hashes']!=hashes or plan['claim']!=cases[case['id']]['claim']:
                raise ValueError('plan_or_corpus_changed')
            for task in plan['tasks']:
                state=task['state']
                if state['query']!=cases[case['id']]['query'] or state['requested_as_of']!=packet['as_of']:
                    raise ValueError('claim_context_changed')
                if task.get('blocked') or any(d!=docs.get(d['path']) for d in state['sources']):
                    raise ValueError('source_body_or_context_changed')
                for path in task['targets']:
                    if arm=='scope_time_v3' and [d['path'] for d in state['sources']]!=packet['allowed_contexts'][case['id']][path]:
                        raise ValueError('label_context_mismatch')


def analyze(packet, manifest, reviewers, receipts):
    indexed=labels(packet,reviewers); validate_context(packet,manifest)
    rows=[]; tasks={}; coverage=[]
    for case in manifest['cases']:
        by_arm={}
        for arm,plan in case['plans'].items():
            result=summarize(plan,receipts)
            coverage.append({'case_id':case['id'],'arm':arm,'usable':result['usable'],'coverage':result['coverage']})
            by_arm[arm]={t['targets'][0]:t for t in plan['tasks'][1:]}
        for doc in packet['documents']:
            path=doc['path']; label=indexed[case['id'],path]
            row={'case_id':case['id'],'path':path,**label,'role':'citation' if path in case['plans']['scope_time_v3']['claim']['citation_paths'] else 'counterevidence'}
            if row['role']=='counterevidence':
                for arm,key in [('temporal_v2','counter_0'),('scope_time_v3','relation')]:
                    task=by_arm[arm].get(path)
                    row[arm]=answer(case['plans'][arm],task,receipts,key) if task else None
                    if arm=='scope_time_v3' and task:tasks[case['id'],path]=task
                row['expected_v3_relation']=RELATION.get(label['consensus'][0])
                row['expected_v2_counter']=label['consensus'][3]
            rows.append(row)
    counter=[r for r in rows if r['role']=='counterevidence']
    metrics={}
    for case in ['all',*[c['id'] for c in manifest['cases']]]:
        subset=[r for r in counter if case=='all' or r['case_id']==case]
        metrics[case]={arm:score([{'expected':r[expected],'actual':r[arm]} for r in subset])
                      for arm,expected in [('temporal_v2','expected_v2_counter'),('scope_time_v3','expected_v3_relation')]}
    matched=[]
    for r in counter:
        if r['consensus'][0] in {'agrees','silent'} and r['consensus'][3]=='clear' and r['temporal_v2'] and r['scope_time_v3']:
            matched.append({'case_id':r['case_id'],'path':r['path'],
                'delta':r['scope_time_v3']['confidence']-r['temporal_v2']['confidence'],
                'v2_judgment':r['temporal_v2']['judgment'],'v3_judgment':r['scope_time_v3']['judgment'],
                'correct_clear_became_low_confidence':r['temporal_v2']['judgment']=='clear' and above_gate(r['temporal_v2'])
                    and r['scope_time_v3']['judgment']=='compatible' and not above_gate(r['scope_time_v3'])})
    pairs=[]; lookup={(r['case_id'],r['path']):r for r in counter}
    for first,second in [('S01','S02'),('S03','S04'),('S05','S06')]:
        group=[]
        for path in sorted(d['path'] for d in packet['documents']):
            a,b=lookup.get((first,path)),lookup.get((second,path))
            if not a or not b or a['consensus'][0]!='silent' or b['consensus'][0]!='silent':continue
            if not a['scope_time_v3'] or not b['scope_time_v3']:continue
            group.append({'path':path,'exact_except_claim_text':only_claim_text_differs(tasks[first,path],tasks[second,path]),
                'confidence_first':a['scope_time_v3']['confidence'],'confidence_second':b['scope_time_v3']['confidence'],
                'choice_first':a['scope_time_v3']['judgment'],'choice_second':b['scope_time_v3']['judgment'],
                'delta':b['scope_time_v3']['confidence']-a['scope_time_v3']['confidence']})
        pairs.append({'case_pair':[first,second],
                      'exact_pairs':[r for r in group if r['exact_except_claim_text']],
                      'confounded_pairs':[r for r in group if not r['exact_except_claim_text']]})
    return {'packet_sha256':packet['packet_sha256'],'source_manifest_digest':digest(manifest),
        'reviewer_hashes':[digest(r) for r in reviewers],
        'thresholds':{'confidence':CONFIDENCE_FLOOR,'selected_probability':PROBABILITY_FLOOR},
        'label_agreement':{'pairs':len(rows),'full_agreement':sum(r['full_agreement'] for r in rows),
            'by_dimension':{key:sum(r['consensus'][i] is not None for r in rows) for i,key in enumerate(['relationship','scope','time','applicable'])}},
        'metrics':metrics,'coverage':coverage,'matched_clear_pairs':matched,'polarity_pairs':pairs,'rows':rows,
        'limitations':['Two AI reviewers, not human ground truth. Disagreements remain explicit; metrics use consensus only for the dimension they assess.',
            'V2 and V3 questions have different semantics. Only appropriate label dimensions are compared.',
            'Associations and paired single attempts do not identify an internal provider mechanism. Invalid receipts remain incomplete; nothing is retried or promoted.']}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--packet',type=Path,required=True);p.add_argument('--protocol',type=Path,required=True)
    p.add_argument('--manifest',type=Path,required=True);p.add_argument('--receipts',type=Path,required=True)
    p.add_argument('--labels',nargs=2,type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args(); read=lambda path:json.loads(path.read_text())
    packet,protocol=read(a.packet),read(a.protocol)
    if protocol['packet_sha256']!=packet['packet_sha256'] or protocol['source_manifest_sha256']!=sha256(a.manifest.read_bytes()):
        raise ValueError('protocol_binding_changed')
    result=analyze(packet,read(a.manifest),[read(x) for x in a.labels],{x.stem:read(x) for x in a.receipts.glob('*.json')})
    result['protocol_sha256']=sha256(a.protocol.read_bytes())
    result['implementation_sha256']=sha256(Path(__file__).read_bytes())
    a.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'label_agreement':result['label_agreement'],'metrics':result['metrics']['all']}))


if __name__=='__main__':main()
