"""Embedding orchestration boundaries exercised on real disposable SQLite state."""
import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class EmbeddingServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root/'wiki').mkdir()
        for name in ('alpha', 'beta'):
            (self.root/f'wiki/{name}.md').write_text(f'# {name}\nEvidence for {name}.')
        self.calls = []

    def embed(self, client, text, model, dimensions):
        self.calls.append(text)
        return [1.0, 0.0]

    def services(self, embed=None):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.embedding_jobs'))
        from tests.embedding_service_support import services
        return services(self.root, embed or self.embed)

    def test_async_enqueue_coalesces_then_drains_bounded_batches(self):
        index, queue, batch, jobs = self.services()
        first = jobs.maybe_auto()
        second = jobs.maybe_auto()
        self.assertTrue(index.context.database_path.exists())
        self.assertEqual(first['job_id'], second['job_id'])
        self.assertTrue(second['coalesced'])
        self.assertEqual(self.calls, [])
        result = jobs.drain(1)
        self.assertEqual(result['jobs'][0]['status'], 'queued')
        self.assertEqual(result['jobs'][0]['result']['updated'], 1)
        self.assertEqual(jobs.drain(1)['jobs'][0]['status'], 'done')
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(batch.reindex_pending()['updated'], 0)

    def test_provider_runs_after_service_connections_close(self):
        connections = []
        class Tracked(sqlite3.Connection):
            closed = False
            def close(self):
                self.closed = True
                super().close()
        connect = sqlite3.connect
        def tracked(*args, **kwargs):
            kwargs['factory'] = Tracked
            conn = connect(*args, **kwargs)
            connections.append(conn)
            return conn
        def embed(*args):
            self.assertTrue(connections)
            self.assertTrue(all(c.closed for c in connections))
            return self.embed(*args)
        index, queue, batch, jobs = self.services(embed)
        index.rebuild()
        with patch('second_brain_mcp.embedding_batch.sqlite3.connect', side_effect=tracked):
            result = batch.reindex_pending()
        self.assertEqual(result['updated'], 2)
        self.assertTrue(all(c.closed for c in connections))

    def test_retry_wait_coalesces_followup_without_resetting_budget(self):
        failed = [False]
        queue_holder = []
        def embed(*args):
            if not failed[0]:
                failed[0] = True
                queue_holder[0].enqueue(limit=2, reason='write_during_provider')
                raise TimeoutError('private details')
            return self.embed(*args)
        index, queue, batch, jobs = self.services(embed)
        queue_holder.append(queue)
        jobs.maybe_auto()
        first = jobs.drain(1)['jobs'][0]
        self.assertEqual(first['status'], 'retry_wait')
        self.assertEqual(first['retry_count'], 1)
        self.assertNotIn('private details', str(first))
        again = jobs.maybe_auto()
        self.assertEqual(again['job_id'], first['id'])
        self.assertEqual(jobs.drain(1)['processed'], 0)
        with sqlite3.connect(index.context.database_path) as conn:
            self.assertEqual(conn.execute('SELECT job_limit FROM embedding_jobs WHERE id=?', (first['id'],)).fetchone()[0], 2)
            conn.execute("UPDATE embedding_jobs SET next_attempt_at='2000-01-01' WHERE status='retry_wait'")
        self.assertEqual(jobs.drain(1)['jobs'][0]['status'], 'done')

    def test_full_refresh_reuses_existing_embeddings(self):
        index, queue, batch, jobs = self.services()
        first = batch.reindex_all()
        second = batch.reindex_all()
        self.assertEqual(first['updated'], 2)
        self.assertEqual(second['updated'], 0)
        self.assertEqual(second['reused'], 2)
        self.assertEqual(len(self.calls), 2)

    def test_worker_lock_excludes_second_drainer(self):
        from second_brain_mcp.embedding_worker_lock import embedding_drain_lock
        index, queue, batch, jobs = self.services()
        jobs.maybe_auto()
        with embedding_drain_lock(index.context.database_path) as acquired:
            self.assertTrue(acquired)
            self.assertEqual(jobs.drain(1)['processed'], 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(queue.status()['queued'], 1)


if __name__ == '__main__':
    unittest.main()
