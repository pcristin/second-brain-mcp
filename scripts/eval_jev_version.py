#!/usr/bin/env python3
"""Frozen Jev-only model comparison; never writes production verification results."""
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import vault_root
from second_brain_mcp.project_catalog import canonical_json, sha256
from second_brain_mcp.split_verification import build_plan, summarize
from second_brain_mcp.read_verification import _evaluate, snapshot, enabled
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.typesafe_client import TypeSafeHttpClient, TypeSafeError, validate_result
from second_brain_mcp.verification_context import VerificationContext
from scripts.eval_split_verification import once, write_json, metrics, implementation_hashes, sources_unchanged
from scripts.drain_embedding_queue import load_env_file

MODELS = ('jev-1.13.0', 'jev-1.14.0')


def freeze_case(case):
    baseline = build_plan(documents=case['documents'], claim=case['claim'],
        query=case['query'], as_of=case['as_of'], model=MODELS[0], baseline=True)
    candidate = deepcopy(baseline)
    candidate['model'] = MODELS[1]
    for task in candidate['tasks']:
        encoded = canonical_json({'state': task['state'], 'questions': task['questions'],
                                  'model': MODELS[1]}).encode()
        task.update(id=sha256(encoded), bytes=len(encoded))
    candidate['fingerprint'] = sha256(canonical_json({k:v for k,v in candidate.items()
                                                    if k != 'fingerprint'}).encode())
    return {'id': case['id'], 'split': case['split'], 'expected': case.get('expected'),
            'hashes': baseline['hashes'], 'plans': dict(zip(MODELS, (baseline, candidate)))}


def labeled_cases(packet_path, reviews):
    packet = json.loads(packet_path.read_text())
    digest = sha256(packet_path.read_bytes())
    ids = [case['id'] for case in packet['cases']]
    if len(ids) != len(set(ids)) or len(reviews) != 2 or reviews[0]['reviewer_id'] == reviews[1]['reviewer_id']:
        raise ValueError('invalid_review_identity')
    indexed = []
    for review in reviews:
        rows = {row['id']: row for row in review['cases']}
        if review['packet_sha256'] != digest or len(rows) != len(review['cases']) or set(rows) != set(ids):
            raise ValueError('incomplete_or_misbound_review')
        for case in packet['cases']:
            row = rows[case['id']]
            docs = {d['path']: d['text'] for d in case['documents']}
            if (row['label'] not in {'supported', 'contradicted', 'insufficient'} or not row['rationale']
                    or len(row['reviewed_paths']) != len(docs) or set(row['reviewed_paths']) != set(docs)
                    or not row['evidence']):
                raise ValueError('incomplete_review')
            for quote in row['evidence']:
                if not quote['quote'] or quote['quote'] not in docs[quote['path']]:
                    raise ValueError('invalid_review_quote')
        indexed.append(rows)
    cases, disagreements = [], []
    for case in packet['cases']:
        labels = [review[case['id']]['label'] for review in indexed]
        expected = labels[0] == 'supported' if labels[0] == labels[1] else None
        if labels[0] != labels[1]:
            disagreements.append({'id': case['id'], 'labels': labels})
        cases.append(freeze_case({**case, 'expected': expected}))
    return cases, disagreements


def freeze(packet_path, label_paths, record_path, root):
    reviews = [json.loads(p.read_text()) for p in label_paths]
    cases, disagreements = labeled_cases(packet_path, reviews)
    record = json.loads(record_path.read_text())
    context = VerificationContext(root, TriageConfig(), None, lambda: nullcontext(0))
    _, documents, warnings = snapshot(context, record['paths'])
    if warnings or {d['path']:d['sha256'] for d in documents} != record['hashes']:
        raise ValueError('source_changed_or_excluded')
    for i, claim in enumerate(record['claims']):
        cases.append(freeze_case({'id': f'observed-{i}', 'split': 'observed',
            'query': record['query'], 'as_of': record['as_of'], 'claim': claim, 'documents': documents}))
    frozen = {'schema': 'jev-version-eval-v1', 'cases': cases, 'source_root': str(root),
        'source_hashes': record['hashes'], 'packet_sha256': sha256(packet_path.read_bytes()),
        'reviews': reviews, 'disagreements': disagreements,
        'implementation_hashes': implementation_hashes(),
        'limitations': ['AI labels, not human ground truth.', 'Observed policy cases are unlabelled diagnostics.',
                        'No prompt changes, score resampling or production eligibility.'],
        'promotion_rule': 'No production promotion from this experiment alone; require useful acceptance without incorrect acceptance on fresh agreed labels and complete real-corpus coverage.'}
    frozen['implementation_hashes']['scripts/eval_jev_version.py'] = sha256(Path(__file__).read_bytes())
    frozen['fingerprint'] = sha256(canonical_json(frozen).encode())
    return frozen


def valid_manifest(frozen):
    if frozen['fingerprint'] != sha256(canonical_json({k:v for k,v in frozen.items() if k != 'fingerprint'}).encode()):
        raise ValueError('manifest_changed')
    root = Path(__file__).resolve().parents[1]
    if any(sha256((root/p).read_bytes()) != h for p,h in frozen['implementation_hashes'].items()):
        raise ValueError('implementation_changed')


def unchanged(frozen):
    return sources_unchanged({'source_root': frozen['source_root'],
                             'cases': [{'hashes': frozen['source_hashes']}]})


def checked_receipts(frozen, receipts):
    checked = {}
    for case in frozen['cases']:
        for model, plan in case['plans'].items():
            for task in plan['tasks']:
                if task['id'] not in receipts: continue
                receipt = receipts[task['id']]
                try:
                    if receipt['request_sha256'] != task['id']:
                        raise ValueError('receipt_identity_mismatch')
                    if receipt.get('result'):
                        if receipt.get('failure'): raise ValueError('ambiguous_receipt')
                        validate_result(receipt['result'], task['questions'], model)
                    elif not isinstance(receipt.get('failure'), str) or not receipt['failure']:
                        raise ValueError('invalid_failure_receipt')
                    checked[task['id']] = receipt
                except (KeyError, TypeError, ValueError, AttributeError, TypeSafeError):
                    checked[task['id']] = {'request_sha256': task['id'], 'failure':'invalid_receipt'}
    return checked


def report(frozen, receipts):
    receipts = checked_receipts(frozen, receipts)
    rows = [{'id': case['id'], 'split': case['split'], 'expected': case['expected'],
             'arm': model, 'result': summarize(plan, receipts)}
            for case in frozen['cases'] for model, plan in case['plans'].items()]
    current = unchanged(frozen)
    if not current:
        for row in rows:
            if row['split'] == 'observed':
                row['result']['usable'] = False
                row['result']['coverage']['complete'] = False
                row['result']['blockers'].append({'phase':'snapshot','reason':'source_changed'})
    return {'rows': rows, 'metrics': metrics(rows), 'sources_unchanged': current,
            'disagreements': frozen['disagreements'], 'production_eligible': False,
            'attempts': len(receipts), 'failures': sum(not r.get('result') for r in receipts.values()),
            'unknown_usage_attempts': sum(not r.get('result') for r in receipts.values()),
            'input_tokens': sum(r['result']['usage']['input_tokens'] for r in receipts.values() if r.get('result'))}


def run(frozen, output, root, live):
    valid_manifest(frozen)
    if root.resolve() != Path(frozen['source_root']).resolve():
        raise ValueError('source_root_changed')
    directory = output/'receipts'
    receipts = {}
    for case in frozen['cases']:
        for model, plan in case['plans'].items():
            for task in plan['tasks']:
                path = directory/(task['id']+'.json')
                if path.exists():
                    try: receipts[task['id']] = json.loads(path.read_text())
                    except (ValueError, UnicodeError): receipts[task['id']] = None
    receipts = checked_receipts(frozen, receipts)
    if live:
        directory.mkdir(exist_ok=True)
        load_env_file(root/'.env.local')
        config = TriageConfig.from_environment()
        store = TriageStore(root)
        if not enabled(VerificationContext(root, config, None, lambda: nullcontext(0))) or not config.credential_fingerprint:
            raise ValueError('configured_verification_unavailable')
    halt = any(r.get('failure') and r['failure'] != 'provider_invalid_answer'
               for r in receipts.values())
    for i, case in enumerate(frozen['cases']):
        models = list(MODELS)
        if i % 2 == 0: models.reverse()
        for model in models:
            for task in case['plans'][model]['tasks']:
                path = directory/(task['id']+'.json')
                if task['id'] not in receipts and live and not halt:
                    if not unchanged(frozen): raise ValueError('source_changed')
                    context = VerificationContext(root, replace(config, model=model),
                        TypeSafeHttpClient(model=model, timeout_seconds=10), lambda: nullcontext(0))
                    def attempt():
                        started = time.monotonic()
                        raw, hit, failure = _evaluate(context, store, task['state'], task['questions'],
                            'jev_version_eval:'+frozen['fingerprint']+':'+task['id'], True)
                        return {'request_sha256':task['id'],'result':raw,'cache_hit':hit,
                                'failure':failure,'elapsed_seconds':time.monotonic()-started}
                    receipts[task['id']] = once(path, task['id'], attempt)
                    # Never keep spending through provider failure; completed and
                    # unattempted rows remain visible in the final report.
                    failure = receipts[task['id']].get('failure')
                    halt = bool(failure and failure != 'provider_invalid_answer')
            if live:
                result = summarize(case['plans'][model], receipts)
                print(json.dumps({'case':case['id'],'model':model,'usable':result['usable'],
                                  'coverage':result['coverage'],'halted':halt}),flush=True)
    result = report(frozen, receipts)
    if live: write_json(output/'results.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--packet',type=Path)
    parser.add_argument('--labels',type=Path,nargs=2)
    parser.add_argument('--record',type=Path)
    parser.add_argument('--root',type=Path,default=vault_root())
    parser.add_argument('--live',action='store_true')
    parser.add_argument('--replay',action='store_true')
    args=parser.parse_args()
    if args.live and args.replay: parser.error('live and replay are exclusive')
    manifest=args.output/'manifest.json'
    if args.live or args.replay:
        frozen=json.loads(manifest.read_text())
        result=run(frozen,args.output,args.root,args.live)
        print(json.dumps({k:result[k] for k in ('metrics','attempts','failures','input_tokens','production_eligible')}))
    else:
        args.output.mkdir(parents=True,exist_ok=True,mode=0o700)
        frozen=freeze(args.packet,args.labels,args.record,args.root)
        if manifest.exists(): raise ValueError('manifest_already_exists')
        write_json(manifest,frozen)
        print(json.dumps({'cases':len(frozen['cases']),'disagreements':frozen['disagreements'],
                          'requests':sum(len(p['tasks']) for c in frozen['cases'] for p in c['plans'].values())}))


if __name__ == '__main__': main()
