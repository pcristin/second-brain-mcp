"""Two fast reads that begin during a standalone save's Git preparation."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import fcntl
import hashlib
import os
from threading import Barrier, Event, local
from unittest.mock import patch

from second_brain_mcp import operation_index, prepared_capture_git
from second_brain_mcp.query_cache import QueryEmbeddingCache
from second_brain_mcp.recall_diagnostics import capture_recall_diagnostics
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault
from second_brain_mcp.vault_updates import WIKI_SOURCE_LOCK_REL
from tests.second_brain_test_support import FakeOpenAIClient


def preparing_save_case(root, seed_pages, query, decision, source):
    root.mkdir()
    if seed_pages(root)['outcome'] != 'applied':
        raise RuntimeError('failed to seed preparation overlap fixture')

    def new_vault():
        return Vault(root, write_enabled=True, openai_enabled=True, openai_client=FakeOpenAIClient(),
                     embedding_model='fixture', embedding_dimensions=3, triage_config=TriageConfig())

    writer = new_vault()
    readers = [new_vault(), new_vault()]
    writer.reindex_embeddings()
    context = readers[0].recall.context
    QueryEmbeddingCache(context.database_path).put(
        query, context.embedding_model, context.embedding_dimensions, [1., 0., 0.],
        provider=context.provider, space_id=context.space_id)
    source_digest = hashlib.sha256((root / source).read_bytes()).hexdigest()

    ready = Event()
    local_complete = Barrier(3)
    resume_readers = Event()
    writer_blocked = Event()
    state = local()
    prepare = prepared_capture_git.prepare_git
    flock = fcntl.flock
    cache_get = QueryEmbeddingCache.get

    def at_preparation(*args, **kwargs):
        ready.set()
        local_complete.wait(timeout=10)
        plan = prepare(*args, **kwargs)
        if plan is None:
            raise AssertionError('real Git preparation did not produce a candidate')
        state.awaiting_exclusive = True
        return plan

    def at_cache(*args, **kwargs):
        state.attempts += 1
        if state.attempts == 1:
            local_complete.wait(timeout=10)
            if not resume_readers.wait(10):
                raise TimeoutError('writer missed canonical admission')
        return cache_get(*args, **kwargs)

    def at_flock(fd, operation):
        if (getattr(state, 'awaiting_exclusive', False) and operation == fcntl.LOCK_EX
                and os.path.samestat(os.fstat(fd), (root / WIKI_SOURCE_LOCK_REL).stat())):
            state.awaiting_exclusive = False
            # A real nonblocking attempt distinguishes the two legal schedules.
            # Keep readers stopped if a writer can commit between their stages.
            try:
                return flock(fd, operation | fcntl.LOCK_NB)
            except BlockingIOError:
                writer_blocked.set()
                resume_readers.set()
        return flock(fd, operation)

    title = 'Cobalt platform newmarker'
    body = 'The Cobalt platform uses the newmarker timetable.'
    def save():
        try:
            return writer.save_memory(title=title, content=body, page_type='decision')
        finally:
            resume_readers.set()

    def read(vault, text):
        state.attempts = 0
        with capture_recall_diagnostics() as trace:
            result = vault.recall_context(text, limit=5, mode='fast')
        events = trace.snapshot()
        return result, {
            'attempts': state.attempts,
            'initial_snapshots': sum(event['event'] == 'capture_overlap_snapshot' for event in events),
            'invalidations': [event['phase'] for event in events if event['event'] == 'generation_changed'],
        }

    with ExitStack() as stack:
        # Select the production large-index save branch on a small real Git fixture.
        stack.enter_context(patch.object(operation_index, 'MIN_INDEX_BYTES', 0))
        stack.enter_context(patch.object(prepared_capture_git, 'prepare_git', at_preparation))
        stack.enter_context(patch.object(QueryEmbeddingCache, 'get', at_cache))
        stack.enter_context(patch.object(fcntl, 'flock', at_flock))
        pool = stack.enter_context(ThreadPoolExecutor(3))
        saving = pool.submit(save)
        if not ready.wait(10):
            raise TimeoutError('standalone save missed Git preparation')
        futures = [pool.submit(read, vault, text) for vault, text in zip(readers, (query, query+' timetable'))]
        reads = [future.result(timeout=20) for future in futures]
        saved = saving.result(timeout=20)

    def original_evidence(result):
        return (any(item['path'] == decision and 'oldmarker' in item['title']
                    for item in result['recommended_context'])
                and all(item['path'] != saved['path'] for item in result['recommended_context'])
                and any(item['path'] == source and item['content_sha256'] == source_digest
                        and 'oldmarker' in item['source_excerpt'] for item in result['attributed_source_context']))

    fresh = readers[0].recall_context(title, limit=5, mode='fast')
    results, traces = zip(*reads)
    checks = {
        'real_save_committed': saved['commit']['committed'],
        'writer_waited_for_initial_reads': writer_blocked.is_set(),
        'one_attempt_each': all(t['attempts'] == 1 and not t['invalidations'] for t in traces),
        'initial_snapshot_each': all(t['initial_snapshots'] == 1 for t in traces),
        'healthy_cache_hit_and_miss': [r['cache_status'] for r in results] == ['hit', 'miss']
            and all(not r['degraded'] for r in results),
        'both_readers_match_original_evidence': all(original_evidence(r) for r in results),
        'post_save_exact_evidence': not fresh['degraded'] and any(
            item['path'] == saved['path'] and item['title'] == title and body in item['snippet']
            for item in fresh['recommended_context']),
    }
    return {'boundary': 'standalone_save_preparation', 'checks': checks,
            'readers': list(traces), 'passed': all(checks.values())}
