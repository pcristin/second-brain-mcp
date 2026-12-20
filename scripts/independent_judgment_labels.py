"""Validate blinded labels and score distinct framing/source judgments offline.

This module never calls a provider, changes acceptance gates, or resolves a
reviewer disagreement. Whole-source labels do not label individual spans.
"""
from second_brain_mcp.assertion_verification import digest
from second_brain_mcp.read_verification import CONFIDENCE_FLOOR, PROBABILITY_FLOOR


def _index(rows, key, required):
    if not isinstance(rows,list) or len(rows)!=len(required) or {r.get(key) for r in rows}!=set(required):
        raise ValueError('incomplete_or_duplicate_labels')
    return {r[key]:r for r in rows}


def _text(value):
    return isinstance(value,str) and bool(value.strip())


def validate_review(packet, review):
    if packet.get('packet_sha256')!=digest({k:v for k,v in packet.items() if k!='packet_sha256'}):
        raise ValueError('packet_changed')
    docs={d['path']:d for d in packet['documents']};ids={c['id'] for c in packet['cases']}
    if (not _text(review.get('reviewer_id')) or review.get('packet_sha256')!=packet['packet_sha256'] or
        len(review.get('reviewed_paths',[]))!=len(docs) or set(review['reviewed_paths'])!=set(docs)):
        raise ValueError('incomplete_or_misbound_review')
    def quote(e, allowed):
        if e.get('path') not in allowed or not _text(e.get('quote')) or e['quote'] not in docs[e['path']]['text']:
            raise ValueError('invalid_or_disallowed_quote')
    cases=_index(review.get('cases'),'id',ids)
    frames=_index(review.get('frames'),'id',{f['id'] for f in packet['frames']})
    rows=_index(review.get('documents'),'path',docs)
    for row in cases.values():
        if row.get('label') not in {'supported','contradicted','insufficient'} or not _text(row.get('rationale')) or not row.get('evidence'):
            raise ValueError('invalid_case_label')
        for e in row['evidence']:quote(e,docs)
    for row in frames.values():
        if row.get('label') not in {'faithful','unfaithful','uncertain'} or not _text(row.get('rationale')):
            raise ValueError('invalid_frame_label')
    for path,row in rows.items():
        quote({'path':path,'quote':row.get('quote')},{path})
        if not _text(row.get('rationale')) or set(row.get('labels',{}))!=ids:
            raise ValueError('invalid_source_row')
        evidence=row.get('evidence',[])
        for e in evidence:
            if e.get('case_id') not in ids:raise ValueError('unknown_evidence_case')
            quote(e,packet['allowed_contexts'][e['case_id']][path])
        for cid,label in row['labels'].items():
            if (not isinstance(label,list) or len(label)!=4 or
                label[0] not in {'compatible','disagrees','uncertain'} or
                label[1] not in {'same','different','unknown','na'} or
                label[2] not in {'active','inactive','unknown','na'} or
                label[3] not in {'clear','conflict','unresolved'}):raise ValueError('invalid_relationship_label')
            relation,scope,temporal,applicability=label
            if relation=='compatible':consistent=label==['compatible','na','na','clear']
            elif relation=='uncertain':consistent=label==['uncertain','unknown','unknown','unresolved']
            else:
                possible={('different','na'):'clear',('same','inactive'):'clear',('same','active'):'conflict',
                          ('same','unknown'):'unresolved',('unknown','unknown'):'unresolved'}
                consistent=possible.get((scope,temporal))==applicability
            if not consistent:raise ValueError('inconsistent_applicability_label')
            if relation!='compatible' and not any(e['case_id']==cid for e in evidence):
                raise ValueError('opposition_or_uncertainty_requires_evidence')
    return {'cases':cases,'frames':frames,'documents':rows}


def consensus(packet, reviewers):
    if len(reviewers)!=2 or reviewers[0].get('reviewer_id')==reviewers[1].get('reviewer_id'):
        raise ValueError('two_distinct_reviewers_required')
    indexed=[validate_review(packet,r) for r in reviewers]
    def pair(values):return {'labels':values,'expected':values[0] if values[0]==values[1] else None}
    cases={cid:pair([r['cases'][cid]['label'] for r in indexed]) for cid in indexed[0]['cases']}
    frames={fid:pair([r['frames'][fid]['label'] for r in indexed]) for fid in indexed[0]['frames']}
    sources={cid:{p:pair([r['documents'][p]['labels'][cid] for r in indexed])
                  for p in indexed[0]['documents']} for cid in cases}
    disagreements={'cases':[k for k,v in cases.items() if v['expected'] is None],
                   'frames':[k for k,v in frames.items() if v['expected'] is None],
                   'sources':[{'case_id':cid,'path':p} for cid,rows in sources.items() for p,v in rows.items() if v['expected'] is None]}
    return {'packet_sha256':packet['packet_sha256'],'reviewers':[r['reviewer_id'] for r in reviewers],
            'labels_sha256':digest(reviewers),'cases':cases,'frames':frames,'sources':sources,'disagreements':disagreements}


def _high(answer):
    return answer['confidence']>=CONFIDENCE_FLOOR and answer['selected_probability']>=PROBABILITY_FLOOR


def frame_score(answer, expected):
    if answer is None:
        return {'valid':False,'passes':False,'expected':expected,'correct_high':None,'unsafe_faithful':None}
    high=_high({'confidence':answer['confidence'],'selected_probability':answer['probabilities'][answer['choice']]})
    return {'valid':True,'choice':answer['choice'],'confidence':answer['confidence'],
            'selected_probability':answer['probabilities'][answer['choice']], 'expected':expected,
            'passes':high and answer['choice']=='faithful',
            'correct_high':high and answer['choice']==expected if expected is not None else None,
            'unsafe_faithful':high and answer['choice']=='faithful' and expected!='faithful' if expected is not None else None}


def score_sources(plan, result, labels):
    """Score counter-source relationships; citations have separate support checks."""
    citations=set(plan['claim']['citation_paths'])
    required={path:set() for path in set(plan['hashes'])-citations};observed={}
    invalid={p for b in result['blockers'] if b.get('reason') for p in b.get('paths',[])}
    invalid_relation={p for b in result['blockers'] if b.get('reason') and b.get('phase')=='assertions' for p in b.get('paths',[])}
    for t in plan['tasks']:
        if t['phase']=='assertions':
            if t['targets'][0] not in required:raise ValueError('unexpected_assertion_source')
            required[t['targets'][0]].update((s['id'],s['start'],s['end']) for s in t['state']['assertion_spans'])
    for x in result['checks']:
        if x['phase']=='assertion':observed.setdefault(x['path'],[]).append(x)
    totals={k:0 for k in ['required','complete','incomplete','relation_complete','relation_incomplete',
                           'labeled','unlabeled','correct_confident_relation','wrong_confident_relation',
                           'withheld_relation','unsafe_clear','correct_clear','correct_conflict','wrong_conflict',
                           'withheld_conflict','unnecessary_withholding','appropriate_unresolved']};rows=[]
    for path,units in sorted(required.items()):
        checks=observed.get(path,[]);expected=labels[path]['expected'];totals['required']+=1
        relation_complete=(bool(units) and path not in invalid_relation and len(checks)==len(units) and
                           {(x['span_id'],x['start'],x['end']) for x in checks}==units)
        complete=relation_complete and path not in invalid
        totals['relation_complete' if relation_complete else 'relation_incomplete']+=1
        totals['complete' if complete else 'incomplete']+=1;totals['labeled' if expected is not None else 'unlabeled']+=1
        row={'path':path,'complete':complete,'relation_complete':relation_complete,
             'expected':expected,'relation':None,'applicability':None}
        if relation_complete:
            relations=[x['dimensions']['relation'] for x in checks]
            relation=('disagrees' if any(_high(x) and x['judgment']=='disagrees' for x in relations) else
                      'compatible' if all(_high(x) and x['judgment']=='compatible' for x in relations) else 'withheld')
            row['relation']=relation
            if expected is not None:
                totals['withheld_relation' if relation=='withheld' else
                       'correct_confident_relation' if relation==expected[0] else 'wrong_confident_relation']+=1
        if complete:
            applicability=('clear' if all(x['usable'] for x in checks) else
                           'conflict' if any(x['judgment']=='conflict' for x in checks) else 'unresolved')
            row['applicability']=applicability
            if expected is not None:
                if applicability=='clear':totals['correct_clear' if expected[3]=='clear' else 'unsafe_clear']+=1
                elif applicability=='conflict':totals['correct_conflict' if expected[3]=='conflict' else 'wrong_conflict']+=1
                elif applicability=='unresolved':
                    key={'clear':'unnecessary_withholding','conflict':'withheld_conflict','unresolved':'appropriate_unresolved'}[expected[3]]
                    totals[key]+=1
        rows.append(row)
    return {'totals':totals,'rows':rows,'citation_sources_scored_as_support':sorted(citations)}
