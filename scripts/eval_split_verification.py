#!/usr/bin/env python3
"""Frozen paired evaluation. Opt-in live calls share the production Jev ledger.

No production briefing policy or canonical source is modified. Receipts include
failures and interrupted attempts; resuming never retries those requests.
"""
from contextlib import nullcontext
import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import env_file, vault_root
from second_brain_mcp.frontmatter import parse_frontmatter, strip_frontmatter
from second_brain_mcp.project_catalog import canonical_json, sha256
from second_brain_mcp.split_verification import build_plan, summarize
from second_brain_mcp.read_verification import _evaluate, enabled, MAX_DOCUMENT_BYTES
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.verification_context import VerificationContext
from scripts.drain_embedding_queue import load_env_file

FIXTURE = Path(__file__).resolve().parents[1] / 'tests/evals/split_verification.json'


def implementation_hashes():
    root = FIXTURE.parents[2]
    paths = [Path(__file__), root / 'scripts/drain_embedding_queue.py',
             *sorted((root / 'second_brain_mcp').rglob('*.py'))]
    return {str(p.relative_to(root)): sha256(p.read_bytes()) for p in paths}


def sources_unchanged(frozen):
    if not frozen.get('source_root'):
        return True
    root = Path(frozen['source_root']).resolve()
    try:
        return all((root / p).resolve().is_relative_to(root)
                   and sha256((root / p).read_bytes()) == h
                   for c in frozen['cases'] for p, h in c['hashes'].items())
    except (OSError, ValueError):
        return False


def load_fixture(path):
    fixture = json.loads(path.read_text())
    ids = [c['id'] for c in fixture['cases']]
    if len(ids) != len(set(ids)) or any(type(c['expected']) is not bool for c in fixture['cases']):
        raise ValueError('invalid_fixture')
    return fixture


def freeze_fixture(fixture, output):
    cases = []
    for case in fixture['cases']:
        # Identical paths across order variants preserve positive request identity.
        identity = case['id'].removesuffix('-reversed')
        texts = [case['positive'], *case['evidence'], *[
            f'Unrelated museum record {i}: the west gallery opens at 10:00.'
            for i in range(case['neutral_count'])]]
        documents = [{'path': f'wiki/{identity}-{i}.md', 'text': text,
                      'sha256': sha256(text.encode()), 'metadata': {'privacy': 'personal'}}
                     for i, text in enumerate(texts)]
        claim = {'text': case['claim'], 'citation_paths': [documents[0]['path']]}
        if case.get('reverse'):
            documents = list(reversed(documents))
        plans = {arm: build_plan(documents=documents, claim=claim, query=fixture['query'],
                 as_of=fixture['as_of'], model='jev-1.13.0', baseline=arm == 'baseline')
                 for arm in ('baseline', 'split')}
        cases.append({**case, 'hashes': plans['split']['hashes'], 'plans': plans})
    return {'fixture_sha256': sha256(canonical_json(fixture).encode()),
            'limitations': fixture['limitations'], 'cases': cases}


def freeze_record(record_path, root):
    """Diagnostic-only comparison against a previously frozen complete corpus.

The historical record defines the scope, not today's membership. Every original
hash must still match; any exclusion blocks the experiment instead of shrinking it.
"""
    record = json.loads(record_path.read_text())
    documents = []
    for path in record['paths']:
        if not path.startswith('wiki/') or '..' in path.split('/'):
            raise ValueError('invalid_source_path')
        absolute = (root / path).resolve()
        if not absolute.is_relative_to(root.resolve()):
            raise ValueError('source_path_escape')
        raw = absolute.read_bytes()
        if len(raw) > MAX_DOCUMENT_BYTES or sha256(raw) != record['hashes'][path]:
            raise ValueError('source_changed_or_oversized')
        text = raw.decode()
        documents.append({'path': path, 'sha256': sha256(raw),
                          'metadata': parse_frontmatter(text) or {}, 'text': strip_frontmatter(text)})
    cases = []
    # Exactly the three withheld policy claims identified before this experiment.
    for i, claim in enumerate(record['claims'][:3]):
        plan = build_plan(documents=documents, claim=claim, query=record['query'],
                          as_of=record['as_of'], model=record['model'])
        cases.append({'id': f'observed-policy-{i}', 'split': 'diagnostic', 'expected': None,
                      'hashes': plan['hashes'], 'plans': {'split': plan}})
    return {'fixture_sha256': sha256(canonical_json(record).encode()), 'cases': cases,
            'source_root': str(root), 'limitations': ['Historical frozen corpus, not a current briefing.',
                'No independent truth labels or fresh paired baseline; diagnostic outcomes only.']}


def write_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def once(path, request_id, attempt):
    if path.exists():
        value = json.loads(path.read_text())
        if value['request_sha256'] != request_id:
            raise ValueError('receipt_identity_mismatch')
        return value
    # Exclusive marker survives interruption; it is a withheld result on resume.
    with path.open('x') as handle:
        json.dump({'request_sha256': request_id, 'failure': 'attempt_interrupted'}, handle)
    value = attempt()
    if value['request_sha256'] != request_id:
        raise ValueError('receipt_identity_mismatch')
    write_json(path, value)
    return value


def metrics(rows):
    groups = {}
    for row in rows:
        key = row['split'] + '/' + row['arm']
        group = groups.setdefault(key, {'cases': 0, 'labeled': 0, 'correct': 0,
            'incorrect_acceptances': 0, 'unnecessary_abstentions': 0,
            'useful_abstentions': 0, 'accepted': 0, 'complete_coverage': 0, 'incomplete_cases': 0})
        expected, actual = row['expected'], row['result']['usable']
        group['cases'] += 1
        group['accepted'] += actual
        group['complete_coverage'] += row['result']['coverage']['complete']
        group['incomplete_cases'] += not row['result']['coverage']['complete']
        if expected is None:
            continue
        group['labeled'] += 1
        if not row['result']['coverage']['complete']:
            continue  # Still in all-case denominator; never a useful semantic abstention.
        group['correct'] += actual == expected
        group['incorrect_acceptances'] += actual and not expected
        group['unnecessary_abstentions'] += expected and not actual
        group['useful_abstentions'] += not expected and not actual
    return groups


def evaluate(frozen, output, context, *, summarizer=summarize):
    store = TriageStore(context.root)
    receipts_dir = output / 'receipts'; receipts_dir.mkdir(exist_ok=True)
    rows = []
    for index, case in enumerate(frozen['cases']):
        # Alternate arm order; do not let all baseline calls precede all candidate calls.
        arms = list(case['plans'])
        if index % 2:
            arms.reverse()
        for arm in arms:
            plan = case['plans'][arm]; receipts = {}
            for task in plan['tasks']:
                def attempt():
                    if task.get('blocked'):
                        return {'request_sha256': task['id'], 'failure': 'context_unavailable',
                                'local_blockers': task['blocked']}
                    if not sources_unchanged(frozen):
                        return {'request_sha256': task['id'], 'failure': 'source_changed'}
                    start = time.monotonic()
                    raw, hit, failure = _evaluate(context, store, task['state'], task['questions'],
                        'split_eval:' + frozen['fixture_sha256'] + ':' + task['id'], True)
                    return {'request_sha256': task['id'], 'result': raw, 'cache_hit': hit,
                            'failure': failure, 'elapsed_seconds': time.monotonic() - start}
                receipts[task['id']] = once(receipts_dir / (task['id'] + '.json'), task['id'], attempt)
            result = summarizer(plan, receipts)
            rows.append({'id': case['id'], 'split': case['split'], 'expected': case['expected'],
                         'arm': arm, 'result': result, 'requests': list(receipts)})
            print(json.dumps({'case': case['id'], 'arm': arm, 'usable': result['usable'],
                'coverage': result['coverage'], 'blockers': len(result['blockers'])}), flush=True)
            write_json(output / 'results.json', {'rows': rows, 'metrics': metrics(rows)})
    unique = {p.stem: json.loads(p.read_text()) for p in receipts_dir.glob('*.json')}
    totals = {'unique_attempts': len(unique),
        'completed_results': sum(bool(r.get('result')) for r in unique.values()),
        'input_tokens': sum(r['result']['usage']['input_tokens'] for r in unique.values() if r.get('result')),
        'elapsed_request_seconds': sum(r.get('elapsed_seconds', 0) for r in unique.values())}
    # Real source edits invalidate the whole frozen run's suitability for publishing.
    unchanged = sources_unchanged(frozen)
    if not unchanged:
        for row in rows:
            row['result']['usable'] = False
            row['result']['coverage']['complete'] = False
            row['result']['blockers'].append({'phase': 'snapshot', 'reason': 'source_changed'})
    report = {'rows': rows, 'metrics': metrics(rows), 'totals': totals,
              'sources_unchanged': unchanged, 'limitations': frozen['limitations'],
              'production_eligible': False}
    write_json(output / 'results.json', report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--fixture', type=Path, default=FIXTURE)
    parser.add_argument('--record', type=Path)
    parser.add_argument('--root', type=Path, default=vault_root())
    parser.add_argument('--env-file', type=Path, default=env_file())
    parser.add_argument('--live', action='store_true')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    frozen = freeze_record(args.record, args.root) if args.record else freeze_fixture(load_fixture(args.fixture), args.output)
    # Bind prompts AND runner implementation so resumed runs cannot mix policies.
    frozen['implementation_hashes'] = implementation_hashes()
    manifest = args.output / 'manifest.json'
    if manifest.exists():
        if json.loads(manifest.read_text()) != frozen:
            raise ValueError('frozen_manifest_changed')
    else:
        write_json(manifest, frozen)
    if not args.live:
        print(json.dumps({'frozen': str(manifest), 'cases': len(frozen['cases']),
                          'requests': sum(len(p['tasks']) for c in frozen['cases'] for p in c['plans'].values())}))
        return
    load_env_file(args.env_file)
    config = TriageConfig.from_environment()
    context = VerificationContext(args.root, config, None, lambda: nullcontext(0))
    if not enabled(context) or not config.credential_fingerprint:
        raise ValueError('configured_verification_unavailable')
    report = evaluate(frozen, args.output, context)
    print(json.dumps({'metrics': report['metrics'], 'totals': report['totals']}))


if __name__ == '__main__':
    main()
