"""Durable queue recovery must survive restarts without retrying every timer tick."""
import io
import json
import os
import socket
import sqlite3
import urllib.error
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from tests.second_brain_test_support import FakeOpenAIClient, VaultTestCase
from second_brain_mcp.server import Vault
from second_brain_mcp.embeddings import OpenAIHttpClient


class NetworkClient(FakeOpenAIClient):
    error = urllib.error.URLError(socket.gaierror(-3, 'private DNS details'))
    def embed_text(self, text, model, dimensions):
        if self.error:
            raise self.error
        return super().embed_text(text, model, dimensions)


class EmbeddingRetryTests(VaultTestCase):
    def setup_queue(self, client=None):
        _, root = self.make_root()
        client = client or NetworkClient()
        vault = Vault(root, openai_enabled=True, write_enabled=True, openai_client=client)
        with patch.dict(os.environ, {'SECOND_BRAIN_AUTO_EMBEDDINGS': 'openai'}):
            vault.save_memory(title='Alpha recovery', content='Alpha durable content.')
        return root, vault, client

    def make_due(self, root):
        with sqlite3.connect(root / '.second-brain-cache/retrieval.sqlite3') as conn:
            conn.execute("UPDATE embedding_jobs SET next_attempt_at='2000-01-01T00:00:00+00:00' WHERE status='retry_wait'")

    def test_network_retry_survives_restart_and_coalesces_new_save(self):
        root, vault, client = self.setup_queue()
        first = vault.drain_embedding_queue()['jobs'][0]
        self.assertEqual(first['status'], 'retry_wait')
        self.assertNotIn('private', json.dumps(first))
        self.assertEqual(first['result']['failures'][0]['failure_code'], 'dns')
        restarted = Vault(root, openai_enabled=True, write_enabled=True, openai_client=client)
        self.assertEqual(restarted.drain_embedding_queue()['processed'], 0)
        with patch.dict(os.environ, {'SECOND_BRAIN_AUTO_EMBEDDINGS': 'openai'}):
            saved = restarted.save_memory(title='Beta recovery', content='Beta durable content.')
        self.assertEqual(saved['embedding_refresh']['job_id'], first['id'])
        self.assertEqual(restarted.drain_embedding_queue()['processed'], 0)
        self.make_due(root)
        client.error = None
        result = restarted.drain_embedding_queue()['jobs'][0]
        self.assertEqual(result['status'], 'done')
        self.assertEqual(result['result']['remaining'], 0)

    def test_network_retries_stop_at_finite_budget(self):
        root, vault, _ = self.setup_queue()
        statuses = []
        for _ in range(6):
            result = vault.drain_embedding_queue()
            statuses.extend(j['status'] for j in result['jobs'])
            self.make_due(root)
        self.assertEqual(statuses, ['retry_wait'] * 4 + ['failed'])
        self.assertEqual(vault.drain_embedding_queue()['processed'], 0)

    def test_legacy_failures_recover_once_without_retrying_every_old_job(self):
        root, vault, client = self.setup_queue()
        db = root / '.second-brain-cache/retrieval.sqlite3'
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE embedding_jobs SET status='failed', attempts=1, result_json=?", (json.dumps({'failed': 1, 'failures': [{'error': 'embedding failure: URLError'}]}),))
        first = vault.drain_embedding_queue()
        self.assertEqual(first['processed'], 0)
        self.assertEqual(first['queue'].get('retry_wait'), 1)
        for _ in range(5):
            self.make_due(root)
            vault.drain_embedding_queue()
        self.assertEqual(vault.drain_embedding_queue()['processed'], 0)
        self.assertEqual(vault.embedding_status()['embedding_queue']['failed'], 1)

    def test_http_error_classification_preserves_sanitized_retry_semantics(self):
        for code, body, expected, retry in [(401, b'private token', 'authentication', False), (429, b'{"error":{"code":"insufficient_quota"}}', 'quota', False), (429, b'private rate details', 'rate_limit', True), (503, b'private service details', 'provider_unavailable', True), (400, b'private input', 'invalid_request', False)]:
            with self.subTest(code=code, expected=expected):
                client = OpenAIHttpClient('test-only')
                exc = urllib.error.HTTPError('https://api.openai.com/v1/embeddings', code, 'private reason', {}, io.BytesIO(body))
                with patch('urllib.request.urlopen', side_effect=exc):
                    root, vault, _ = self.setup_queue(client)
                    result = vault.drain_embedding_queue()['jobs'][0]
                self.assertEqual(result['status'], 'retry_wait' if retry else 'failed')
                self.assertEqual(result['result']['failures'][0].get('failure_code'), expected)
                self.assertNotIn('private', json.dumps(result))

    def test_retry_after_delays_next_call_and_does_not_repeat_http_request_immediately(self):
        client = OpenAIHttpClient('test-only')
        calls = []
        def unavailable(*args, **kwargs):
            calls.append(1)
            raise urllib.error.HTTPError('https://api.openai.com/v1/embeddings', 429, 'private', {'Retry-After': '600'}, io.BytesIO(b'{}'))
        root, vault, _ = self.setup_queue(client)
        start = datetime.now(timezone.utc)
        with patch('urllib.request.urlopen', side_effect=unavailable):
            first = vault.drain_embedding_queue()['jobs'][0]
        self.assertEqual(len(calls), 1)
        due = datetime.fromisoformat(first['next_attempt_at'])
        self.assertGreaterEqual((due - start).total_seconds(), 600)
        self.assertLess((due - start).total_seconds(), 605)
        self.assertEqual(vault.drain_embedding_queue()['processed'], 0)

    def test_retry_wait_is_superseded_when_embedding_lineage_changes(self):
        root, vault, _ = self.setup_queue()
        vault.drain_embedding_queue()
        with patch.dict(os.environ, {'SECOND_BRAIN_EMBEDDING_MODEL': 'changed-model'}):
            result = vault.drain_embedding_queue()
        self.assertEqual(result['processed'], 0)
        self.assertEqual(result['queue']['superseded'], 1)
        self.assertEqual(result['queue']['retry_wait'], 0)

    def test_reclaimed_running_old_lineage_is_superseded_before_provider_call(self):
        root, vault, _ = self.setup_queue()
        with sqlite3.connect(root / '.second-brain-cache/retrieval.sqlite3') as conn:
            conn.execute("UPDATE embedding_jobs SET status='running', model='old-model'")
        result = vault.drain_embedding_queue()
        self.assertEqual(result['processed'], 0)
        self.assertEqual(result['queue']['superseded'], 1)

    def test_new_save_during_failure_does_not_bypass_backoff(self):
        class SaveDuringFailure(NetworkClient):
            callback = None
            def embed_text(self, *args):
                callback, self.callback = self.callback, None
                if callback:
                    callback()
                return super().embed_text(*args)
        client = SaveDuringFailure()
        root, vault, _ = self.setup_queue(client)
        def save():
            with patch.dict(os.environ, {'SECOND_BRAIN_AUTO_EMBEDDINGS': 'openai'}):
                vault.save_memory(title='During failure', content='Beta new content.')
        client.callback = save
        first = vault.drain_embedding_queue(max_jobs=4)
        self.assertEqual(first['queue']['retry_wait'], 1)
        self.assertEqual(first['queue']['queued'], 0)
        self.assertEqual(vault.drain_embedding_queue()['processed'], 0)
        self.make_due(root)
        client.error = None
        self.assertEqual(vault.drain_embedding_queue()['jobs'][0]['result']['remaining'], 0)

    def test_existing_schema_migrates_and_legacy_history_is_not_replayed(self):
        root, vault, _ = self.setup_queue()
        with sqlite3.connect(root / '.second-brain-cache/retrieval.sqlite3') as conn:
            columns = [r[1] for r in conn.execute('PRAGMA table_info(embedding_jobs)')]
            for name in ['retry_count', 'next_attempt_at', 'failure_code', 'legacy_retry_checked']:
                if name in columns:
                    conn.execute(f'ALTER TABLE embedding_jobs DROP COLUMN {name}')
            conn.execute("UPDATE embedding_jobs SET status='failed', result_json=?", (json.dumps({'failed':1, 'failures':[{'error':'embedding failure: URLError'}]}),))
            conn.execute("INSERT INTO embedding_jobs (status,reason,job_limit,provider,space_id,model,dimensions,pending_before,attempts,created_at,updated_at,result_json,error) SELECT status,reason,job_limit,provider,space_id,model,dimensions,pending_before,attempts,created_at,updated_at,result_json,error FROM embedding_jobs")
        result = vault.drain_embedding_queue()
        self.assertEqual(result['processed'], 0)
        self.assertEqual(result['queue']['retry_wait'], 1)
        self.assertEqual(result['queue']['failed'], 1)

    def test_large_batch_stops_on_provider_outage_without_attempting_every_chunk(self):
        class CountNetwork(NetworkClient):
            calls = 0
            def embed_text(self, *args):
                self.calls += 1
                return super().embed_text(*args)
        client = CountNetwork()
        root, vault, _ = self.setup_queue(client)
        result = vault.drain_embedding_queue()['jobs'][0]
        self.assertGreater(result['result']['pending_before'], 1)
        self.assertEqual(client.calls, 1)
        self.assertEqual(result['status'], 'retry_wait')
        self.assertGreater(result['result']['remaining'], 1)

    def test_legacy_recovery_uses_existing_active_job_instead_of_second_retry(self):
        root, vault, _ = self.setup_queue()
        with sqlite3.connect(root / '.second-brain-cache/retrieval.sqlite3') as conn:
            conn.execute("INSERT INTO embedding_jobs (status,reason,job_limit,provider,space_id,model,dimensions,pending_before,attempts,created_at,updated_at,result_json,error) SELECT 'failed',reason,job_limit,provider,space_id,model,dimensions,pending_before,1,created_at,updated_at,?,error FROM embedding_jobs", (json.dumps({'failed': 1, 'failures': [{'error':'embedding failure: URLError'}]}),))
        result = vault.drain_embedding_queue()
        self.assertEqual(result['queue']['retry_wait'], 1)
        self.assertEqual(result['queue']['failed'], 1)
