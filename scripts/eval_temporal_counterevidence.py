#!/usr/bin/env python3
"""Fresh frozen split-v1 / temporal-v2 comparison; no production integration."""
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
from second_brain_mcp.temporal_selection import normalize_path_list
from second_brain_mcp.read_verification import enabled
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.verification_context import VerificationContext
from scripts.drain_embedding_queue import load_env_file
from scripts.eval_split_verification import evaluate, implementation_hashes, write_json

FIXTURE = Path(__file__).resolve().parents[1] / 'tests/evals/temporal_counterevidence.json'


def freeze_fixture(path):
    fixture = json.loads(path.read_text()); cases = []
    ids = [c['id'] for c in fixture['cases']]
    if len(set(ids)) != len(ids):
        raise ValueError('duplicate_case_id')
    for case in fixture['cases']:
        if type(case['expected']) is not bool:
            raise ValueError('invalid_expected_label')
        original = case['documents']
        prefix = sha256(case['id'].encode())[:16]
        # Opaque source names prevent case names such as "reversal" leaking labels.
        paths = {d['id']: f'wiki/fixture-{prefix}-{i:02d}.md' for i, d in enumerate(original)}
        if len(paths) != len(original):
            raise ValueError('duplicate_document_id')
        documents, labels = [], {}
        for doc in original:
            metadata = deepcopy(doc['metadata'])
            for key in ('supersedes', 'superseded_by'):
                if key in metadata:
                    metadata[key] = [paths.get(p, f'wiki/fixture-{prefix}-missing-{sha256(p.encode())}.md')
                                     for p in normalize_path_list(metadata[key])]
            documents.append({'path': paths[doc['id']], 'text': doc['text'], 'metadata': metadata,
                'sha256': sha256(canonical_json({'metadata': metadata, 'text': doc['text']}).encode())})
            if doc['id'] not in case['citation_ids']:
                if doc['expected_relation'] not in {'clear', 'conflict', 'unresolved'}:
                    raise ValueError('invalid_relation_label')
                labels[paths[doc['id']]] = doc['expected_relation']
        claim = {'text': case['claim'], 'citation_paths': [paths[p] for p in case['citation_ids']]}
        args = dict(documents=documents, claim=claim, query=case['query'], as_of=case['as_of'], model='jev-1.13.0')
        plans = {'split_v1': split_plan(**args), 'temporal_v2': temporal_plan(**args)}
        cases.append({'id': case['id'], 'split': case['split'], 'expected': case['expected'],
            'label_reason': case['label_reason'], 'target_labels': labels,
            'plans': plans, 'hashes': plans['temporal_v2']['hashes']})
    return {'fixture_sha256': sha256(canonical_json(fixture).encode()), 'cases': cases,
            'limitations': fixture['limitations']}


def relation_metrics(frozen, rows):
    cases = {c['id']: c for c in frozen['cases']}; groups = {}
    for row in rows:
        group = groups.setdefault(row['split'] + '/' + row['arm'], {'targets': 0,
            'examined': 0, 'correct_choices': 0, 'clear_abstentions': 0,
            'unsafe_clear_acceptances': 0, 'unexamined': 0})
        checks = {d['path']: d for d in row['result']['checks'] if d['phase'] == 'counterevidence'}
        for path, label in cases[row['id']]['target_labels'].items():
            group['targets'] += 1
            if path not in checks:
                group['unexamined'] += 1
                continue
            judgment = checks[path]
            group['examined'] += 1
            group['correct_choices'] += judgment['judgment'] == label
            group['clear_abstentions'] += label == 'clear' and not judgment['usable']
            group['unsafe_clear_acceptances'] += label != 'clear' and judgment['usable']
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--fixture', type=Path, default=FIXTURE)
    parser.add_argument('--root', type=Path, default=vault_root())
    parser.add_argument('--env-file', type=Path, default=env_file())
    parser.add_argument('--live', action='store_true')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    frozen = freeze_fixture(args.fixture)
    frozen['implementation_hashes'] = {**implementation_hashes(),
        'scripts/eval_temporal_counterevidence.py': sha256(Path(__file__).read_bytes())}
    path = args.output / 'manifest.json'
    if path.exists():
        if json.loads(path.read_text()) != frozen:
            raise ValueError('frozen_manifest_changed')
    else:
        write_json(path, frozen)
    if not args.live:
        print(json.dumps({'frozen': str(path), 'cases': len(frozen['cases']),
            'tasks': sum(len(p['tasks']) for c in frozen['cases'] for p in c['plans'].values())}))
        return
    load_env_file(args.env_file)
    config = TriageConfig.from_environment()
    context = VerificationContext(args.root, config, None, lambda: nullcontext(0))
    if not enabled(context) or not config.credential_fingerprint:
        raise ValueError('configured_verification_unavailable')
    report = evaluate(frozen, args.output, context)
    report['relation_metrics'] = relation_metrics(frozen, report['rows'])
    write_json(args.output / 'results.json', report)
    print(json.dumps({k: report[k] for k in ('metrics', 'relation_metrics', 'totals')}))


if __name__ == '__main__':
    main()
