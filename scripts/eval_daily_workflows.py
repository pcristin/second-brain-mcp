#!/usr/bin/env python3
"""Synthetic post-transcription/extraction journeys; no Telegram or provider calls."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault

FIXTURE = Path(__file__).resolve().parents[1] / 'tests/evals/daily_workflows.json'


def fresh(root):
    return Vault(root, write_enabled=True, openai_enabled=False, triage_config=TriageConfig())


def seed(root):
    (root / 'wiki').mkdir()
    (root / 'wiki/index.md').write_text('# Wiki\n')
    for args in (('init', '-q'), ('config', 'user.name', 'Daily workflow fixture'),
                 ('config', 'user.email', 'fixture@example.invalid'), ('add', '.'),
                 ('commit', '-qm', 'Synthetic fixture')):
        subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True)


def answer_case(vault, case, expected_path=None, *, expect_abstention=False):
    started = time.monotonic()
    result = vault.answer_context(case['query'])
    paths = [item['path'] for item in result.get('citations', [])]
    abstained = result.get('status') != 'answered'
    supported = (expected_path in paths and case.get('required', '').casefold()
                 in result.get('answer', '').casefold()) if expected_path else not paths
    return {'passed': abstained if expect_abstention else not abstained and supported,
            'status': result.get('status'), 'citation_paths': paths,
            'abstained': abstained, 'expected_abstention': expect_abstention,
            'elapsed_ms': round((time.monotonic() - started) * 1000, 2)}


def summarize(cases, review):
    answers = [c for c in cases if 'expected_abstention' in c]
    answerable = [c for c in answers if not c['expected_abstention']]
    unsupported = [c for c in answers if c['expected_abstention']]
    return {'passed': all(c['passed'] for c in cases), 'cases': cases,
            'case_count': len(cases), 'passing_cases': sum(c['passed'] for c in cases),
            'abstention': {
                'answerable_cases': len(answerable),
                'unnecessary_abstentions': sum(c['abstained'] for c in answerable),
                'unsupported_cases': len(unsupported),
                'useful_abstentions': sum(c['abstained'] for c in unsupported),
                'unsupported_answers': sum(not c['abstained'] for c in unsupported)},
            'owner_review_burden': review}


def journey(root, fixture):
    seed(root)
    vault = fresh(root)
    cases = []
    paths = {}
    for key in ('voice', 'russian'):
        case = fixture[key]
        source = vault.ingest_source(title=case['title'], content=case['content'],
            source_type='voice-transcript', source_uri=f'https://example.invalid/telegram/{key}',
            notes='Synthetic supplied transcript; no audio decoding tested.')
        # Explicit owner-confirmed fact; source ingestion alone must not promote it.
        result = vault.save_memory(title=case['title'], content=case['content'],
            page_type='decision', scope='daily-fixture', confidence='high',
            valid_from='2026-01-01', sources=[source['raw_path']], speaker_role='owner')
        paths[key] = result['path']
        if key == 'voice':
            voice_raw_path = source['raw_path']
            voice_raw_before = (root / voice_raw_path).read_bytes()
        cases.append({'id': key + '-provenance', 'passed': source['raw_path'] in
                      (root / result['path']).read_text() and case['content'] in
                      (root / source['raw_path']).read_text()})
    pdf = fixture['pdf']
    source = vault.ingest_source(title=pdf['title'], content=pdf['content'],
        source_type='pdf', source_uri='https://example.invalid/zephyr-manual.pdf',
        notes='Synthetic supplied PDF extraction; no PDF decoder tested.')
    raw_before = (root / source['raw_path']).read_bytes()
    vault = fresh(root)  # later conversation: no in-memory conversational context
    vault.rebuild_retrieval_index()
    for key in ('voice', 'russian'):
        cases.append({'id': key + '-later-paraphrase', **answer_case(vault, fixture[key], paths[key])})
    found = vault.search_sources(pdf['query'])
    cases.append({'id': 'pdf-explicit-source-retrieval', 'passed': any(
        row['path'] == source['raw_path'] and any(pdf['required'] in snippet.get('text', '') for snippet in row.get('snippets', [])) for row in found)})
    cases.append({'id': 'pdf-source-not-owner-fact', **answer_case(vault, pdf, expect_abstention=True)})
    cases.append({'id': 'unknown-fact', **answer_case(vault, {'query': fixture['unsupported_query']}, expect_abstention=True)})
    correction = fixture['correction']
    changed = vault.update_memory(operation_id='daily-fixture-correction', previous_paths=[paths['voice']],
        expected_hashes={paths['voice']: hashlib.sha256((root / paths['voice']).read_bytes()).hexdigest()},
        title=correction['title'], content=correction['content'], reason='Owner correction in another conversation',
        scope='daily-fixture', effective_at=datetime.now(timezone.utc).isoformat())
    vault = fresh(root)
    vault.rebuild_retrieval_index()
    corrected = answer_case(vault, correction, changed['path'])
    corrected['passed'] = corrected['passed'] and paths['voice'] not in corrected['citation_paths']
    cases.append({'id': 'cross-conversation-correction', **corrected})
    cases.append({'id': 'correction-preserves-original-source', 'passed': raw_before == (root / source['raw_path']).read_bytes() and voice_raw_before == (root / voice_raw_path).read_bytes()})
    before = (root / 'reviews/inbox.md').read_bytes()
    for _ in range(3):
        vault.answer_context(correction['query'])
        vault.recall_context(fixture['russian']['query'], mode='fast', include_recent=False)
    after = (root / 'reviews/inbox.md').read_bytes()
    source_reviews = after.count(b'- Status: unresolved')
    cases.append({'id': 'reads-add-no-owner-reviews', 'passed': before == after})
    return summarize(cases, {'source_ingest_reviews': source_reviews,
        'source_ingests': 3, 'repeat_read_review_delta': after.count(b'- Status: unresolved') - before.count(b'- Status: unresolved'),
        'owner_decisions': None, 'owner_minutes': None,
        'interpretation': 'Source review entries are not counted as owner decisions; live triage and owner time unmeasured.'})


def evaluate(fixture_path=FIXTURE):
    fixture = json.loads(Path(fixture_path).read_text())
    # Even accidentally enabled environment flags cannot send a provider request.
    with tempfile.TemporaryDirectory(prefix='daily-workflows-') as temporary, \
         patch('socket.socket.connect', side_effect=AssertionError('offline evaluation forbids network')):
        result = journey(Path(temporary), fixture)
    return {'fixture_version': fixture['version'], **result,
        'limitations': ['Synthetic supplied voice transcripts and PDF text; ASR, PDF extraction and Telegram delivery untested.',
            'Offline lexical answers, not Jev verification or semantic cross-language recall.',
            'Owner review time, live triage burden and natural-traffic latency require owner testing.']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixture', type=Path, default=FIXTURE)
    args = parser.parse_args()
    report = evaluate(args.fixture)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
