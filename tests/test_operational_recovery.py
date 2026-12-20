"""Failure-path regressions: no paid calls or production state required."""
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from second_brain_mcp.vault import Vault
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.memory_validation import clean_content, redact_sensitive_text
from second_brain_mcp.triage_evidence import sensitive_text


class SensitiveExamplesTests(unittest.TestCase):
    def test_safe_examples_remain_readable_and_eligible(self):
        for text in ['OPENAI_API_KEY=test', 'password=example', 'TOKEN="dummy"',
                     'Removed the token= parameter from the URL', 'Removed parameter `token=`.',
                     'api_key=<redacted>', 'password="[REDACTED]"']:
            with self.subTest(text=text):
                self.assertEqual(clean_content(text), text)
                self.assertFalse(sensitive_text(text))
                self.assertEqual(redact_sensitive_text(text), text)

    def test_real_assignments_and_mixed_examples_stay_blocked(self):
        for text in ['OPENAI_API_KEY=test-real-credential', 'password="example real"',
                     'password=example123', 'token= abc123', 'api_key: `actual-credential`',
                     'password=)ActualSecret123', 'token=example,actual-credential', 'token="test"suffix',
                     'token=\nactual-credential', '"api_key": "actual-credential"',
                     'OPENAI_API_KEY=test\nSERVICE_TOKEN=actual-credential',
                     'password=example\n' + 'sk-' + 'A'*25,
                     'API_KEY=dummy\n-----BEGIN PRIVATE KEY-----\nprivate\n-----END PRIVATE KEY-----']:
            with self.subTest(text=text):
                with self.assertRaises(ValueError): clean_content(text)
                self.assertTrue(sensitive_text(text))
                self.assertNotEqual(redact_sensitive_text(text), text)
                self.assertNotIn('actual-credential', redact_sensitive_text(text))


class TriageHealthTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def health(self, enabled=True):
        from second_brain_mcp.triage_health import triage_health
        return triage_health(self.root, TriageConfig(enabled=enabled))

    def test_disabled_does_not_create_database(self):
        self.assertTrue(self.health(False)['ok'])
        self.assertFalse((self.root/'.second-brain-state').exists())

    def test_missing_and_corrupt_ledger_are_explicit(self):
        self.assertIn('triage_database_missing', self.health()['reasons'])
        path=self.root/'.second-brain-state/triage.sqlite3';path.parent.mkdir();path.write_bytes(b'broken')
        self.assertIn('triage_database_corrupt', self.health()['reasons'])
        self.assertEqual(path.read_bytes(), b'broken')

    def test_healthy_database_still_requires_recent_worker_progress(self):
        from second_brain_mcp.triage_health import record_worker_heartbeat
        TriageStore(self.root)
        self.assertIn('triage_worker_missing', self.health()['reasons'])
        record_worker_heartbeat(self.root, now=time.time()-900)
        self.assertIn('triage_worker_stale', self.health()['reasons'])
        record_worker_heartbeat(self.root)
        self.assertTrue(self.health()['ok'])

    def test_native_health_propagates_failure_without_disabling_search(self):
        (self.root/'wiki').mkdir();(self.root/'wiki/index.md').write_text('# Index\nA note.\n')
        vault=Vault(self.root, triage_config=TriageConfig(enabled=True))
        vault.rebuild_retrieval_index()
        result=vault.health_status()
        self.assertFalse(result['ok']);self.assertTrue(result['available'])
        self.assertIn('triage_database_missing', result['reasons'])
        self.assertFalse(result['triage']['ok'])

    def test_triage_status_contract_includes_existing_ledger_budget(self):
        from jsonschema import validate
        from second_brain_mcp.tool_contracts_triage import TRIAGE_OUTPUT_SCHEMAS
        vault=Vault(self.root)
        validate(vault.triage_status(),TRIAGE_OUTPUT_SCHEMAS['triage_status'])
        TriageStore(self.root)
        result=vault.triage_status()
        self.assertFalse(result['local_token_budget']['provider_balance_checked'])
        validate(result,TRIAGE_OUTPUT_SCHEMAS['triage_status'])


class EmbeddingRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);(self.root/'wiki').mkdir()
        (self.root/'wiki/index.md').write_text('# Index\nA note.\n')
        self.vault=Vault(self.root, openai_enabled=True, openai_client=object())
        self.vault.rebuild_retrieval_index()
        self.job=self.vault._enqueue_embedding_job(limit=10, reason='regression')['job_id']
        self.path=self.vault._retrieval_db_path()

    def test_interrupted_job_is_reclaimed_by_next_drainer(self):
        with patch.object(Vault,'reindex_pending_embeddings',side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):self.vault.drain_embedding_queue()
        other=Vault(self.root,openai_enabled=True,openai_client=object())
        with patch.object(Vault,'reindex_pending_embeddings',return_value={'remaining':0}) as provider:
            result=other.drain_embedding_queue()
        self.assertEqual(result['processed'],1);provider.assert_called_once()
        self.assertEqual(result['queue']['running'],0)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute('SELECT status,attempts FROM embedding_jobs WHERE id=?',(self.job,)).fetchone(),('done',2))

    def test_live_drainer_cannot_be_reclaimed_by_competitor(self):
        other=Vault(self.root,openai_enabled=True,openai_client=object())
        def running(*args, **kwargs):
            result=other.drain_embedding_queue()
            self.assertEqual(result['processed'],0)
            self.assertEqual(result['queue']['running'],1)
            return {'remaining':0}
        with patch.object(Vault,'reindex_pending_embeddings',side_effect=running) as provider:
            result=self.vault.drain_embedding_queue()
        self.assertEqual(result['processed'],1);provider.assert_called_once()

    def test_sigkill_releases_lock_and_running_job_is_recovered(self):
        script = """
import sqlite3, sys, time
from pathlib import Path
from second_brain_mcp.embedding_worker_lock import embedding_drain_lock
with embedding_drain_lock(Path(sys.argv[1])) as owned:
    assert owned
    with sqlite3.connect(sys.argv[1]) as db:
        db.execute("UPDATE embedding_jobs SET status='running'")
    print('running', flush=True)
    time.sleep(30)
"""
        child=subprocess.Popen([sys.executable,'-c',script,str(self.path)],stdout=subprocess.PIPE,text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(),'running')
            with patch.object(Vault,'reindex_pending_embeddings') as provider:
                self.assertEqual(self.vault.drain_embedding_queue()['processed'],0)
                provider.assert_not_called()
            child.kill();child.wait(timeout=5)
            with patch.object(Vault,'reindex_pending_embeddings',return_value={'remaining':0}) as provider:
                self.assertEqual(self.vault.drain_embedding_queue()['processed'],1)
                provider.assert_called_once()
        finally:
            if child.poll() is None: child.kill();child.wait(timeout=5)
            child.stdout.close()
