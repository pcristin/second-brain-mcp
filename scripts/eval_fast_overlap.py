"""Replay fast recall invalidation at the read boundaries seen under write overlap."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from threading import Event
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.eval_daily_workflows import seed
from scripts.eval_preparing_save_overlap import preparing_save_case
from second_brain_mcp import vault_recall
from second_brain_mcp.memory_operations import FileChange, apply_operation
from second_brain_mcp.query_cache import QueryEmbeddingCache
from second_brain_mcp.recall_diagnostics import capture_recall_diagnostics
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault
from tests.second_brain_test_support import FakeOpenAIClient

QUERY = 'Cobalt platform'
DECISION = 'wiki/decisions/platform.md'
SOURCE = 'wiki/sources/notice.md'


def page(kind, marker):
    return (f'---\ntitle: Cobalt platform {marker}\ntype: {kind}\nprivacy: personal\n'
            f'status: active\n---\n\nThe Cobalt platform uses the {marker} timetable.\n').encode()


def seed_pages(root):
    seed(root)
    return apply_operation(root, operation_id='setup-overlap', kind='supersede', metadata={},
                           changes=[FileChange(path, None, page(kind, 'oldmarker'))
                                    for path, kind in ((DECISION, 'decision'), (SOURCE, 'source'))])


def overlap_case(root, boundary, cached, with_health):
    root.mkdir()
    if seed_pages(root)['outcome'] != 'applied':
        raise RuntimeError('could not seed overlap fixture')
    vault = Vault(root, openai_enabled=True, openai_client=FakeOpenAIClient(),
                  embedding_model='fixture', embedding_dimensions=3, triage_config=TriageConfig())
    vault.reindex_embeddings()
    context = vault.recall.context
    if cached:
        QueryEmbeddingCache(context.database_path).put(
            QUERY, context.embedding_model, context.embedding_dimensions, [1., 0., 0.],
            provider=context.provider, space_id=context.space_id)

    rendezvous = Event()

    def write():
        if not rendezvous.wait(5):
            raise TimeoutError('read missed the overlap boundary')
        changes = [FileChange(path, hashlib.sha256((root/path).read_bytes()).hexdigest(),
                              page(kind, 'newmarker'))
                   for path, kind in ((DECISION, 'decision'), (SOURCE, 'source'))]
        return apply_operation(root, operation_id='correct-platform', kind='supersede',
                               metadata={}, changes=changes)['outcome']

    health_started = Event()

    def health():
        if not rendezvous.wait(5):
            raise TimeoutError('health missed the overlap boundary')
        health_started.set()
        return vault.health_status()

    def interleave(stage):
        if stage == boundary and not rendezvous.is_set():
            rendezvous.set()
            if with_health and not health_started.wait(5):
                raise TimeoutError('health failed to start during read')
            if transaction.result(timeout=5) != 'applied':
                raise RuntimeError('overlapping correction failed')

    get = QueryEmbeddingCache.get
    finalize = vault_recall.finalize_pinned_response

    def cache_get(*args, **kwargs):
        interleave('after_local')
        return get(*args, **kwargs)

    def validate(*args):
        interleave('after_rank')
        return finalize(*args)

    def verify(*args, **kwargs):
        result = context.verify_result(*args, **kwargs)
        interleave('after_verify')
        return result

    def unexpected_provider(*args, **kwargs):
        raise AssertionError('fast recall called a remote provider')

    service = vault_recall.RecallService(replace(
        context, embed_query=unexpected_provider, rerank=unexpected_provider, verify_result=verify))
    with ThreadPoolExecutor(2) as pool:
        transaction = pool.submit(write)
        report = pool.submit(health) if with_health else None
        with patch.object(QueryEmbeddingCache, 'get', cache_get), patch.object(
                vault_recall, 'finalize_pinned_response', validate):
            with capture_recall_diagnostics() as trace:
                result = service.recall_context(QUERY, limit=3)
        health_completed = report is None or bool(report.result(timeout=10))

    canonical = [item for item in result['recommended_context'] if item['path'] == DECISION]
    reports = [item for item in result['attributed_source_context'] if item['path'] == SOURCE]
    current_digest = hashlib.sha256((root / SOURCE).read_bytes()).hexdigest()
    invalidations = [e.get('phase') for e in trace.snapshot() if e['event'] == 'generation_changed']
    checks = {
        'one_traced_invalidation': len(invalidations) == 1,
        'current_decision': any('newmarker' in item['title'] for item in canonical),
        'current_attribution': any(item['content_sha256'] == current_digest
                                   and 'newmarker' in item['source_excerpt'] for item in reports),
        'no_discarded_content': 'oldmarker' not in json.dumps(result),
        'cache_path': result['cache_status'] == ('hit' if cached else 'miss'),
        'coherent_read': not result['degraded'],
        'health_completed': health_completed,
    }
    return dict(boundary=boundary, cached=cached, with_health=with_health, invalidations=invalidations,
                checks=checks, reasons=result['degraded_reasons'], passed=all(checks.values()))


def evaluate(root):
    # Five cache misses, two hits, three write-only and four health/write reads.
    cases = [('after_rank', False, False), ('after_verify', False, False),
             ('after_rank', True, True), ('after_verify', True, True),
             ('after_rank', False, False), ('after_local', False, True),
             ('after_local', False, True)]
    results = [overlap_case(root / str(i), *case) for i, case in enumerate(cases)]
    results.append(preparing_save_case(root / 'preparing', seed_pages, QUERY, DECISION, SOURCE))
    return dict(passed=all(case['passed'] for case in results), cases=results)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        outcome = evaluate(Path(tmp))
    print(json.dumps(outcome, indent=2))
    sys.exit(0 if outcome['passed'] else 1)
