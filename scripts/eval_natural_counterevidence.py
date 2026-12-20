#!/usr/bin/env python3
"""Score frozen real evidence only after two independently supplied blind labels."""
import argparse
from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import env_file, vault_root
from second_brain_mcp.project_catalog import canonical_json, sha256
from second_brain_mcp.split_verification import build_plan as split_plan
from second_brain_mcp.temporal_counterevidence import build_plan as temporal_plan
from second_brain_mcp.read_verification import enabled
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.verification_context import VerificationContext
from scripts.drain_embedding_queue import load_env_file
from scripts.eval_split_verification import evaluate, implementation_hashes, write_json


def _labels(packet, reviewers):
    paths = {d['path'] for d in packet['documents']}
    ids = {c['id'] for c in packet['cases']}
    if len(reviewers) != 2 or any(not isinstance(r.get('reviewer_id'), str) or not r['reviewer_id'].strip() for r in reviewers):
        raise ValueError('two_named_reviewers_required')
    if reviewers[0]['reviewer_id'] == reviewers[1]['reviewer_id']:
        raise ValueError('distinct_reviewers_required')
    indexed = []
    for reviewer in reviewers:
        reviewed = reviewer.get('reviewed_paths', [])
        if (reviewer.get('packet_sha256') != packet['packet_sha256'] or
                not isinstance(reviewed, list) or len(reviewed) != len(paths) or set(reviewed) != paths):
            raise ValueError('incomplete_or_misbound_review')
        cases = reviewer.get('cases', [])
        if len(cases) != len(ids) or {c['id'] for c in cases} != ids:
            raise ValueError('incomplete_case_labels')
        for case in cases:
            evidence = case.get('evidence_paths', [])
            if (case.get('label') not in {'supported', 'contradicted', 'insufficient'} or
                    not isinstance(case.get('rationale'), str) or not case['rationale'].strip() or
                    not isinstance(evidence, list) or not evidence or not set(evidence) <= paths or
                    not isinstance(case.get('unresolved'), list)):
                raise ValueError('invalid_independent_label')
        indexed.append({c['id']: c for c in cases})
    return indexed


def freeze(packet, prelabel, reviewers, *, builders=None, extra_hashes=None):
    """Bind complete evidence, unchanged candidate, plans and independent labels."""
    packet, prelabel, reviewers = deepcopy((packet, prelabel, reviewers))
    digest = sha256(canonical_json({k:v for k,v in packet.items() if k != 'packet_sha256'}).encode())
    if packet.get('packet_sha256') != digest or prelabel.get('packet_sha256') != digest:
        raise ValueError('packet_changed')
    hashes = {**implementation_hashes(), **(extra_hashes or {})}
    if prelabel['implementation_hashes'] != hashes:
        raise ValueError('candidate_changed_since_blinding')
    ids = [c['id'] for c in packet['cases']]
    if not ids or len(set(ids)) != len(ids) or set(prelabel['plans']) != set(ids):
        raise ValueError('invalid_case_set')
    labels = _labels(packet, reviewers)
    cases, disagreements = [], []
    for case in packet['cases']:
        args = dict(documents=packet['documents'], claim=case['claim'], query=case['query'],
                    as_of=packet['as_of'], model='jev-1.13.0')
        factories = builders or {'split_v1':split_plan, 'temporal_v2':temporal_plan}
        plans = {arm:factory(**args) for arm,factory in factories.items()}
        if plans != prelabel['plans'][case['id']]:
            raise ValueError('prelabel_plan_changed')
        pair = [label[case['id']] for label in labels]
        agree = pair[0]['label'] == pair[1]['label']
        if not agree:
            disagreements.append(case['id'])
        cases.append({'id':case['id'], 'split':'independent_model_labels',
            'expected':(pair[0]['label'] == 'supported') if agree else None,
            'independent_labels':pair, 'plans':plans, 'hashes':plans['temporal_v2']['hashes']})
    label_hash = sha256(canonical_json(reviewers).encode())
    return {'fixture_sha256':sha256(canonical_json({'packet':digest,'labels':label_hash}).encode()),
        'packet_sha256':digest, 'label_sha256':label_hash,
        'prelabel_sha256':sha256(canonical_json(prelabel).encode()),
        'snapshot_mode':'immutable_historical', 'as_of':packet['as_of'], 'cases':cases,
        'label_summary':{'cases':len(cases), 'agreed':len(cases)-len(disagreements),
                         'disagreements':disagreements, 'reviewers':[r['reviewer_id'] for r in reviewers]},
        'limitations':[*packet.get('limitations', []),
            'Two blinded AI reviewers, not independent human ground truth; model errors may be correlated.',
            'Disagreements retain expected=null and are excluded from label-dependent metrics, not coverage or cost.',
            'This evaluates evidence support in a historical snapshot, not external truth or current production state.'],
        'implementation_hashes':{**hashes, 'scripts/eval_natural_counterevidence.py':sha256(Path(__file__).read_bytes())}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--packet',type=Path,required=True)
    parser.add_argument('--prelabel',type=Path,required=True)
    parser.add_argument('--labels',type=Path,nargs=2,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--root',type=Path,default=vault_root())
    parser.add_argument('--env-file',type=Path,default=env_file())
    parser.add_argument('--live',action='store_true')
    args = parser.parse_args()
    read = lambda p:json.loads(p.read_text())
    frozen = freeze(read(args.packet),read(args.prelabel),[read(p) for p in args.labels])
    args.output.mkdir(parents=True,exist_ok=True,mode=0o700)
    path = args.output/'manifest.json'
    if path.exists():
        if read(path) != frozen:
            raise ValueError('frozen_manifest_changed')
    else:
        write_json(path,frozen)
    if not args.live:
        print(json.dumps({'label_summary':frozen['label_summary'],'manifest':str(path)}))
        return
    load_env_file(args.env_file)
    config = TriageConfig.from_environment()
    context = VerificationContext(args.root,config,None,lambda:nullcontext(0))
    if not enabled(context) or not config.credential_fingerprint:
        raise ValueError('configured_verification_unavailable')
    report = evaluate(frozen,args.output,context)
    report['label_summary'] = frozen['label_summary']
    write_json(args.output/'results.json',report)
    print(json.dumps({k:report[k] for k in ('metrics','totals','label_summary')}))


if __name__ == '__main__':
    main()
