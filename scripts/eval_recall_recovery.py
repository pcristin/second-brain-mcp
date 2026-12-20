"""Exercise recall and crash recovery on independent, disposable Git vaults."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from multiprocessing import get_context
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.backup_second_brain import create_backup, restore_backup
from scripts.eval_daily_workflows import fresh, seed
from second_brain_mcp.capture_taxonomy import process_capture_taxonomy
from second_brain_mcp.memory_taxonomy import TAXONOMY_VERSION
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.vault import Vault
from second_brain_mcp import vault_recall


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()


def write_page(root, filename, page_type, title, content, *, metadata=''):
    path = root / 'wiki' / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'---\ntitle: {title}\ntype: {page_type}\nstatus: active\n'
        f'privacy: personal\nscope: transit\n{metadata}---\n\n# {title}\n\n{content}\n',
        encoding='utf-8',
    )
    return path.relative_to(root).as_posix()


def recall_eligibility(root):
    seed(root)
    for i in range(40):
        write_page(root, f'concepts/amber-{i}.md', 'concept', 'Amberglass transit', 'Amberglass transit')
    decision = write_page(root, 'decisions/gates.md', 'decision', 'Gate instructions',
                          'Amberglass transit opens the gates at seven.')
    source = write_page(root, 'sources/notice.md', 'source', 'Amberglass transit', 'Amberglass transit')
    predecessor = write_page(root, 'decisions/earlier.md', 'decision', 'Старое расписание',
                             'Янтарный экспресс прибывает утром.', metadata='valid_from: 2024-01-01\n')
    write_page(root, 'decisions/later.md', 'decision', 'Обновление', 'Прибытие перенесено на вечер.',
               metadata=f'valid_from: 2025-01-01\nsupersedes: [{predecessor}]\n')
    vault = fresh(root)
    vault.rebuild_retrieval_index()
    query = 'Amberglass transit'
    unconstrained = vault.recall_context(query, include_recent=False)
    filtered = vault.recall_context(query, include_recent=False, page_types=['decision'], limit=1)
    def current_on(date):
        response = vault.recall_context('Янтарный экспресс', scope='transit', as_of=date, include_recent=False)
        return {item['path'] for item in response['recommended_context'] if item['temporal_state'] == 'current'}

    return {
        'decision_found_below_competing_type_cap':
            [item['path'] for item in filtered['recommended_context']] == [decision],
        'source_discoverable_before_filter':
            source in {item['path'] for item in unconstrained['attributed_source_context']},
        'decision_filter_excludes_attributed_source': not filtered['attributed_source_context'],
        'one_way_predecessor_current_before_effective_date': predecessor in current_on('2024-06-01'),
        'one_way_predecessor_no_longer_current': predecessor not in current_on('2025-06-01'),
    }


def idle_maintenance(root):
    seed(root)
    config = TriageConfig(enabled=True, mode='automatic')
    vault = Vault(root, openai_enabled=False, triage_config=config)
    store = TriageStore(root)
    store.set_state('validation', {'taxonomy': {
        'valid': True, 'complete': True, 'version': TAXONOMY_VERSION,
        'model': config.model, 'cases': 50, 'eligible': 20, 'incorrect_auto': 0,
    }})
    before = vault.mutations.read_generation()
    states = [process_capture_taxonomy(vault, store, None, lambda: datetime.now(timezone.utc))['state']
              for _ in range(3)]
    return {'three_idle_polls_preserve_generation':
                states == ['idle'] * 3 and vault.mutations.read_generation() == before}


def cached_source_verdict(root):
    seed(root)
    path = write_page(root, 'decisions/platform.md', 'decision', 'Opaline platform',
                      'The opaline platform opens at six.', metadata='valid_from: 2024-01-01\n')
    git(root, 'add', path)
    git(root, 'commit', '-qm', 'Original platform notice')
    config = TriageConfig(enabled=True, credential_fingerprint='offline-fixture')

    class RelevantSource:
        def evaluate(self, state, questions):
            answers = {key: {'type': 'choice', 'choice': 'relevant', 'confidence': 1.0,
                             'probabilities': {c: float(c == 'relevant') for c in q['criteria']}}
                       for key, q in questions.items()}
            return {'model': config.model, 'answers': answers, 'usage': {'input_tokens': 10}}

    vault = Vault(root, openai_enabled=False, triage_config=config, typesafe_client=RelevantSource())
    query = 'opaline platform'
    args = dict(page_types=['decision'], include_recent=False)
    original_digest = hashlib.sha256((root / path).read_bytes()).hexdigest()
    edited = False
    finalize = vault_recall.finalize_pinned_response

    def edit_after_cache_hit(context, generation, result):
        nonlocal edited
        verdict = result.get('verification', {})
        if not edited and verdict.get('cache_hit') and any(
            source.get('usable') and source.get('content_sha256') == original_digest
            for source in verdict['sources']
        ):
            fresh(root).update_memory(
                operation_id='eval-platform-correction', previous_paths=[path],
                expected_hashes={path: original_digest}, title='Updated platform',
                content='The platform opens at eight.', scope='transit',
                reason='Corrected opening time', effective_at='2025-01-01',
            )
            edited = True
        return finalize(context, generation, result)

    with patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'}):
        vault.verify_answer(query=query, evidence_paths=[path], claims=[])
        with patch.object(vault_recall, 'finalize_pinned_response', new=edit_after_cache_hit):
            response = vault.recall_context(query, **args)
    return {
        'edit_interleaved_after_real_cached_verdict': edited,
        'late_edit_withholds_stale_source': (
            edited and 'source_generation_changed' in response['degraded_reasons']
            and not response['recommended_context']
            and not any(row['usable'] for row in response.get('verification', {}).get('sources', []))
        ),
    }


CRASH_EXIT = 72


def interrupt_committed_update(root, request):
    # Only the interruption is injected. The writer uses the normal Git, journal,
    # real-index and update paths; os._exit bypasses Python cleanup.
    with patch('second_brain_mcp.memory_operations.ensure_wiki_source_generation',
               side_effect=lambda *args: os._exit(CRASH_EXIT)):
        fresh(root).update_memory(**request)


def committed_recovery(root):
    seed(root)
    previous = write_page(root, 'decisions/timetable.md', 'decision', 'Transit timetable',
                          'The timetable is provisional.', metadata='valid_from: 2024-01-01\n')
    git(root, 'add', previous)
    git(root, 'commit', '-qm', 'Initial timetable')
    (root / 'unrelated.txt').write_text('Unrelated staged work\n')
    git(root, 'add', 'unrelated.txt')
    request = dict(operation_id='eval-transit-correction', previous_paths=[previous],
                   expected_hashes={previous: hashlib.sha256((root / previous).read_bytes()).hexdigest()},
                   title='Transit timetable revision', content='The celadon tram leaves at 07:45.',
                   reason='Confirmed timetable change', scope='transit', effective_at='2025-01-01')
    before = git(root, 'rev-parse', 'HEAD')
    child = get_context('spawn').Process(target=interrupt_committed_update, args=(root, request))
    child.start()
    child.join(30)
    if child.is_alive():
        child.kill()
        child.join()
        raise RuntimeError('writer did not reach interruption')
    if child.exitcode != CRASH_EXIT:
        raise RuntimeError(f'writer missed interruption: {child.exitcode}')
    committed = git(root, 'rev-parse', 'HEAD')
    vault = fresh(root)
    found = vault.recall_context('celadon tram', include_recent=False)
    replay = vault.update_memory(**request)
    path = replay['path']
    checks = {
        'interrupted_write_committed_once': committed != before and git(root, 'rev-parse', 'HEAD') == committed,
        'fresh_reader_recovers_and_finds_new_fact': path in {row['path'] for row in found['recommended_context']},
        'same_request_replays_existing_commit': replay['outcome'] == 'already_applied',
    }
    # Check staging before the independent writer or backup can touch the vault.
    checks['unrelated_staging_preserved'] = (
        git(root, 'diff', '--cached', '--name-only') == 'unrelated.txt'
        and git(root, 'show', ':unrelated.txt') == 'Unrelated staged work'
    )
    saved = vault.save_memory(title='Station notice', content='Northbound service is running.', page_type='log')
    checks['subsequent_write_committed'] = saved['commit']['committed']
    with tempfile.TemporaryDirectory() as tmp:
        archive = create_backup(root, Path(tmp) / 'archives', service_unit=None)
        restored = Path(tmp) / 'restored'
        restore_backup(archive, restored)
        checks['restored_correction_matches'] = (restored / path).read_bytes() == (root / path).read_bytes()
    return checks


def main():
    results = {}
    for scenario in (idle_maintenance, recall_eligibility, cached_source_verdict, committed_recovery):
        with tempfile.TemporaryDirectory(prefix='second-brain-correctness-') as tmp:
            try:
                results.update(scenario(Path(tmp)))
            except Exception as exc:
                results[scenario.__name__] = False
                print(f'{scenario.__name__}: {type(exc).__name__}: {exc}', file=sys.stderr)
    passed = all(results.values())
    print(json.dumps({'passed': passed, 'checks': results}, indent=2))
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
