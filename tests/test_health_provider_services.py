"""Standalone health/provider contracts with no Vault or external calls."""
import importlib.util
import os
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch


class HealthProviderServiceTests(unittest.TestCase):
    def provider(self, enabled=True, client=None, schedule=None):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.provider_service'))
        from second_brain_mcp.provider_service import ProviderContext, ProviderService
        return ProviderService(ProviderContext(
            enabled=enabled, configured_client=client, model=lambda: 'fixture',
            dimensions=lambda: 2, schedule=schedule or (lambda fn, **kw: fn(kw['timeout_seconds']))))

    def test_provider_gate_and_injected_client(self):
        client = object()
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, 'enable-openai'):
                self.provider(False, client).require()
            with self.assertRaisesRegex(ValueError, 'OPENAI_API_KEY'):
                self.provider().require()
            provider = self.provider(client=client)
            provider.require()
            self.assertIs(provider.client(), client)

    def test_known_provider_failure_is_not_retried_and_record_is_sanitized(self):
        class Client:
            calls = 0
            def embed_text(self, *args):
                self.calls += 1
                raise TimeoutError('private payload')
        client = Client()
        provider = self.provider(client=client)
        with self.assertRaises(TimeoutError):
            provider.embed_text(client, 'text', 'fixture', 2)
        self.assertEqual(client.calls, 1)
        record = provider.failure_record('c', 'wiki/a.md', 'A', TimeoutError('secret'))
        self.assertEqual(record['failure_code'], 'timeout')
        self.assertTrue(record['retryable'])
        self.assertNotIn('secret', str(record))

    def test_unknown_failure_gets_existing_single_retry(self):
        class Client:
            calls = 0
            def embed_text(self, *args):
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError('fixture')
                return [1.0, 0.0]
        client = Client()
        self.assertEqual(self.provider(client=client).embed_text(client, 'text', 'fixture', 2), [1.0, 0.0])
        self.assertEqual(client.calls, 2)

    def test_query_embedding_passes_scheduler_remaining_budget(self):
        budgets = []
        class Client:
            def embed_text(self, text, model, dimensions, timeout_seconds=None):
                budgets.append(timeout_seconds)
                return [1.0, 0.0]
        def schedule(fn, **kwargs):
            self.assertEqual(kwargs, dict(timeout_seconds=1.5, diagnostic_kind='embedding'))
            return fn(0.75)
        result = self.provider(client=Client(), schedule=schedule).embed_query('query', 1.5)
        self.assertEqual(result, [1.0, 0.0])
        self.assertEqual(budgets, [0.75])

    def test_index_health_counts_only_matching_lineage_and_hash(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.health_probes'))
        from second_brain_mcp.health_probes import IndexHealthContext, IndexHealthService
        from tests.embedding_service_support import services
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'wiki').mkdir()
            (root/'wiki/a.md').write_text('# Alpha\nEvidence.')
            index, queue, batch, jobs = services(root, lambda *args: [1.0, 0.0])
            batch.reindex_all()
            health = IndexHealthService(IndexHealthContext(
                database_path=index.context.database_path, lineage=queue.context.lineage,
                ensure_schema=queue.context.ensure_schema, is_fresh=index.is_fresh))
            self.assertEqual(health.coverage()['matching_embeddings'], 1)
            self.assertTrue(health.retrieval()['fresh'])
            with sqlite3.connect(index.context.database_path) as conn:
                conn.execute("UPDATE chunk_embeddings SET space_id='incompatible'")
            counts = health.coverage()
            self.assertEqual(counts['matching_embeddings'], 0)
            self.assertEqual(counts['pending_embeddings'], 1)
            self.assertEqual(counts['incompatible_cache_entries'], 1)

    def test_health_report_consumes_subsystem_callbacks(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.health_context'))
        from second_brain_mcp.health_context import HealthReportContext
        from second_brain_mcp.health_report import health_status
        from second_brain_mcp.slo_policy import evaluate_metrics, load_policy
        embedding = dict(model='fixture', dimensions=2, lineage={}, cache_entries=1,
            incompatible_cache_entries=0, chunk_count=1, matching_embeddings=1,
            pending_embeddings=0, missing_config=[], auto_reindex={}, embedding_queue={})
        metrics = {k: {} for k in ['http_requests','tool_calls','embedding_reindexes','eval_runs','jev']}
        metrics['slo'] = evaluate_metrics(load_policy(), metrics)
        context = HealthReportContext(
            write_enabled=False, provider_enabled=False,
            triage=lambda: {'ok': True, 'reasons': []}, embedding=lambda: embedding,
            retrieval=lambda: {'available': True, 'fresh': True}, metrics=lambda: metrics,
            backup=lambda: {'configured': False, 'ok': False},
            connector=lambda: {'ok': True}, lifecycle=lambda: {'expiry_candidates': [1]},
            candidate_limit=lambda: 3, rerank_enabled=lambda: False,
            recent_errors=lambda values: [], capabilities=lambda: {'fixture': True})
        result = health_status(context)
        self.assertTrue(result['ok'])
        self.assertEqual(result['status'], 'healthy')
        self.assertEqual(result['reasons'], [])
        self.assertFalse(result['attention']['action_required'])
        self.assertEqual(result['attention']['guidance'], [])
        slo = result['reliability']['slo']
        self.assertEqual(slo['status'], 'insufficient_data')
        self.assertEqual(slo['checks']['recall.fast.p95_ms']['samples'], 0)
        self.assertGreater(slo['checks']['recall.fast.p95_ms']['required_samples'], 0)
        self.assertEqual(result['memory_intelligence']['expiry_candidate_count'], 1)
        self.assertEqual(result['capabilities'], {'fixture': True})
        degraded = health_status(replace(context, retrieval=lambda: {'available': False, 'fresh': False}))
        self.assertFalse(degraded['ok'])
        self.assertNotEqual(degraded['status'], 'healthy')


if __name__ == '__main__':
    unittest.main()
