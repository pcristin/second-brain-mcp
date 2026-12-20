#!/usr/bin/env python3
"""Offline, request-bound diagnostics; never changes scores or acceptance policy."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.project_catalog import sha256
from second_brain_mcp.split_verification import summarize
from second_brain_mcp.read_verification import CONFIDENCE_FLOOR, PROBABILITY_FLOOR


def _counter_detail(plan, receipts, check):
    task=next(t for t in plan['tasks'] if t['phase']=='counterevidence' and check['path'] in t['targets'])
    index=task['targets'].index(check['path'])
    answer=receipts[task['id']]['result']['answers']['counter_'+str(index)]
    n=len(answer['probabilities'])
    derived=(check['selected_probability']-1/n)/(1-1/n)
    failed=[]
    if check['confidence']<CONFIDENCE_FLOOR:failed.append('confidence')
    if check['selected_probability']<PROBABILITY_FLOOR:failed.append('selected_probability')
    if check['judgment']!='clear':failed.append('judgment')
    return {**check,'kind':'uncertain_clear' if check['judgment']=='clear' else check['judgment'],
        'failed_gates':failed,'request_sha256':task['id'],
        'probabilities':dict(answer['probabilities']),
        'confidence_from_displayed_probability':derived,
        'confidence_display_difference':check['confidence']-derived,
        'implied_probability_at_confidence_floor':1/n+CONFIDENCE_FLOOR*(1-1/n),
        'request_source_paths':[d['path'] for d in task['state']['sources']],
        'declared_validity':[{'path':d['path'],
            **{k:d['metadata'].get(k,'') for k in ('valid_from','valid_until','supersedes','superseded_by')}}
            for d in task['state']['sources']]}


def audit(manifest, receipts):
    rows=[]
    for case in manifest['cases']:
        for arm,plan in case['plans'].items():
            # This validates the plan fingerprint, each request binding and the raw
            # response contract before any score is used for diagnostic interpretation.
            result=summarize(plan,receipts)
            counter=[_counter_detail(plan,receipts,c) for c in result['blockers']
                     if c.get('phase')=='counterevidence' and 'judgment' in c]
            rows.append({'case_id':case['id'],'arm':arm,'expected':case.get('expected'),
                'claim':plan.get('claim',{}),'usable':result['usable'],
                'coverage':result['coverage'],
                'support_checks':[c for c in result['checks'] if c['phase']!='counterevidence'],
                'counterevidence_blockers':counter,
                'operational_blockers':[b for b in result['blockers'] if 'reason' in b]})
    return {'cases':rows,'counterevidence_kinds':dict(Counter(b['kind'] for r in rows for b in r['counterevidence_blockers'])),
        'thresholds':{'confidence':CONFIDENCE_FLOOR,'selected_probability':PROBABILITY_FLOOR},
        'notes':['Offline diagnostics only: original returned scores and summarize acceptance are unchanged.',
            'Derived confidence explains the published Choice formula; rounded wire probabilities may differ slightly. It never replaces returned confidence.',
            'Independent whole-claim labels do not establish per-source relationship ground truth.',
            'Validity fields are original declarations, not local truth or applicability verdicts.'],
        'confidence_definition':'https://docs.typesafe.ai/confidence'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--receipts',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    manifest_bytes=args.manifest.read_bytes()
    receipts={p.stem:json.loads(p.read_text()) for p in args.receipts.glob('*.json')}
    report=audit(json.loads(manifest_bytes),receipts)
    report['manifest_sha256']=sha256(manifest_bytes)
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'case_arms':len(report['cases']),'counterevidence_kinds':report['counterevidence_kinds'],
                      'operational_blockers':sum(len(r['operational_blockers']) for r in report['cases'])}))


if __name__=='__main__':
    main()
