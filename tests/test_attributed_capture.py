"""Recording is independent of model drafting, claim truth and requested review."""
import json
from unittest.mock import Mock, patch
from triage_test_support import GitVaultTestCase
from second_brain_mcp.vault import Vault
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_store import TriageStore


class AttributedCaptureTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.client = Mock()
        self.client.draft_memory.side_effect = AssertionError('recording must not need a model')
        self.vault = Vault(self.root, write_enabled=True, openai_enabled=False,
                           openai_client=self.client, triage_config=TriageConfig(enabled=True))

    def test_record_preserves_original_without_draft_or_review_job(self):
        text = 'Owner prefers a small budget. No purchase approved; deployment remains pending.'
        r = self.vault.capture_memory(content=text, purpose='record', intent='Keep this preference.', scope='budget')
        self.assertEqual(r['outcome'], 'recorded_unverified')
        self.assertEqual(r['recording']['status'], 'complete')
        self.assertEqual(r['verification']['status'], 'unchecked')
        self.assertEqual(r['requested_action']['status'], 'not_requested')
        self.assertFalse(r['review_required'])
        self.assertTrue(r['commit']['committed'])
        self.assertIn(text, (self.root / r['path']).read_text())
        self.assertFalse((self.root / 'reviews/inbox.md').exists())
        self.assertEqual(TriageStore(self.root).status()['pending_verification'], 0)
        self.assertEqual(TriageStore(self.root).jobs(), [])
        self.client.draft_memory.assert_not_called()

    def test_explicit_review_remains_pending_and_retry_does_not_duplicate_it(self):
        kw = dict(content='A says the count is 4; B says 8.', intent='Decide which count is authoritative.', purpose='request_review')
        a = self.vault.capture_memory(**kw)
        b = self.vault.capture_memory(**kw)
        self.assertEqual(a['requested_action']['status'], 'pending')
        self.assertTrue(a['review_required'])
        self.assertEqual(a['requested_action']['review_id'], b['requested_action']['review_id'])
        self.assertEqual((self.root / 'reviews/inbox.md').read_text().count('- Review ID:'), 1)
        self.assertIn(a['path'], (self.root / 'reviews/inbox.md').read_text())

    def test_record_retry_and_restart_reuse_exact_receipt(self):
        a = self.vault.capture_memory(content='Unverified source report.', purpose='record')
        b = Vault(self.root, write_enabled=True).capture_memory(content='Unverified source report.', purpose='record')
        self.assertEqual(a['path'], b['path'])
        self.assertEqual(a['capture_evidence']['content_sha256'], b['capture_evidence']['content_sha256'])
        self.assertFalse((self.root / 'reviews/inbox.md').exists())

    def test_sensitive_input_keeps_existing_redaction_boundary(self):
        r = self.vault.capture_memory(content='api_key=abc123', purpose='record')
        self.assertEqual(r['action'], 'review')
        self.assertNotIn('abc123', (self.root / 'reviews/inbox.md').read_text())

    def test_noncanonical_and_protected_inputs_do_not_bypass_review(self):
        for kw in [dict(trust_zone='external'), dict(trust_zone='untrusted'), dict(trust_zone='protected'), dict(page_type='goal')]:
            with self.subTest(kw=kw):
                r = self.vault.capture_memory(content='A limited report.', purpose='record', **kw)
                self.assertTrue(r['review_required'])
                self.assertFalse(r['verification']['facts_externally_verified'])

    def test_invalid_purpose_rejects_before_writes(self):
        r = self.vault.capture_memory(content='A report.', purpose='approve')
        self.assertEqual(r['outcome'], 'rejected_validation')
        self.assertFalse((self.root / 'raw').exists())

    def test_failed_review_commit_rolls_back_and_retry_recovers(self):
        with patch('second_brain_mcp.memory_operations.commit_exact_paths', side_effect=RuntimeError('fault')):
            with self.assertRaises(RuntimeError):
                self.vault.capture_memory(content='Choose which count is authoritative.', purpose='request_review')
        self.assertFalse((self.root / 'reviews/inbox.md').exists())
        r = self.vault.capture_memory(content='Choose which count is authoritative.', purpose='request_review')
        self.assertEqual(r['requested_action']['status'], 'pending')
        self.assertTrue(r['requested_action']['commit']['committed'])

    def test_interruption_recovery_before_and_after_commit_preserves_other_staging(self):
        for point in ['after_replace:reviews/inbox.md', 'after_ref_update']:
            with self.subTest(point=point):
                self.write('unrelated.txt', point)
                self.git('add', 'unrelated.txt')
                staged = self.git('ls-files', '--stage', 'unrelated.txt')
                def crash(name):
                    if name == point:
                        raise KeyboardInterrupt('simulated process interruption')
                with patch('second_brain_mcp.memory_operations._fault_point', side_effect=crash):
                    with self.assertRaises(KeyboardInterrupt):
                        self.vault.capture_memory(content='Review crash recovery ' + point, purpose='request_review')
                r = Vault(self.root, write_enabled=True).capture_memory(
                    content='Review crash recovery ' + point, purpose='request_review')
                self.assertEqual(r['requested_action']['status'], 'pending')
                self.assertEqual(self.git('ls-files', '--stage', 'unrelated.txt'), staged)
                self.assertEqual((self.root / 'reviews/inbox.md').read_text().count(r['requested_action']['review_id']), 1)

    def test_postcommit_failure_completes_durable_review_without_duplication(self):
        def fault(name):
            if name == 'after_ref_update':
                raise RuntimeError('postcommit fault')
        with patch('second_brain_mcp.memory_operations._fault_point', side_effect=fault):
            a = self.vault.capture_memory(content='Request an explicit review.', purpose='request_review')
        r = self.vault.capture_memory(content='Request an explicit review.', purpose='request_review')
        self.assertEqual(a['requested_action']['review_id'], r['requested_action']['review_id'])
        self.assertTrue(r['requested_action']['replayed'])
        self.assertEqual((self.root / 'reviews/inbox.md').read_text().count('- Review ID:'), 1)
