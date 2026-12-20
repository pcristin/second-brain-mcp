"""Local delivery evidence must not imply recovery or erase earlier success."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_backup_s3


class DeliveryReceiptTests(unittest.TestCase):
    setUp = test_backup_s3.S3DeliveryTests.setUp
    write_backup = test_backup_s3.S3DeliveryTests.write_backup
    deliver = test_backup_s3.S3DeliveryTests.deliver
    def state_value(self):
        return json.loads((self.state / 'delivery-status.json').read_text())

    def health(self, **changes):
        from second_brain_mcp.backup_delivery_health import offhost_backup_health
        config = {'SECOND_BRAIN_OFFHOST_BACKUP_STATE_DIR': str(self.state),
                  'SECOND_BRAIN_OFFHOST_BACKUP_BUCKET': 'example-backup-bucket',
                  'SECOND_BRAIN_OFFHOST_BACKUP_PREFIX': 'second-brain'}
        config.update(changes)
        return offhost_backup_health(config)

    def test_success_persists_and_failed_attempt_preserves_identity(self):
        self.deliver()
        self.assertTrue((self.state / 'delivery-status.json').exists())
        success = self.state_value()['last_success']
        self.write_backup('8765abcd')
        self.client.fail_put = 'archive.gpg'
        with self.assertRaises(RuntimeError):
            self.deliver()
        state = self.state_value()
        self.assertEqual(state['last_success'], success)
        self.assertEqual(state['last_attempt']['status'], 'failed')
        self.assertNotIn('secret', json.dumps(state))
        self.assertEqual((self.state / 'delivery-status.json').stat().st_mode & 0o777, 0o600)
        health = self.health()
        self.assertFalse(health['ok'])
        self.assertTrue(health['delivery_fresh'])
        self.assertIn('offhost_backup_attempt_failed', health['reasons'])
        self.assertFalse(health['recovery_verified'])

    def test_credential_failure_is_recorded_before_client_creation(self):
        self.deliver()
        success = self.state_value()['last_success']
        script = Path(__file__).resolve().parents[1] / 'scripts/upload_private_backup_s3.py'
        result = subprocess.run([sys.executable, str(script), '--source-dir', str(self.source),
                                 '--state-dir', str(self.state), '--bucket', 'example-backup-bucket',
                                 '--credentials', str(self.root / 'secret-sentinel')],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.state_value()['last_attempt']['status'], 'failed')
        self.assertEqual(self.state_value()['last_success'], success)
        self.assertNotIn('secret-sentinel', result.stdout + result.stderr)

    def test_health_is_local_and_tracks_backup_age_as_well_as_readback_age(self):
        self.deliver()
        with patch('socket.create_connection', side_effect=AssertionError('network forbidden')):
            health = self.health()
        self.assertTrue(health['ok'])
        value = self.state_value()
        value['last_success']['backup_created_at'] = (datetime.now(timezone.utc)-timedelta(days=2)).isoformat()
        (self.state/'delivery-status.json').write_text(json.dumps(value))
        health = self.health()
        self.assertFalse(health['ok'])
        self.assertIn('offhost_backup_stale', health['reasons'])

    def test_missing_invalid_future_and_wrong_destination_fail_closed(self):
        self.assertIn('offhost_backup_receipt_missing', self.health()['reasons'])
        self.deliver()
        self.assertIn('offhost_backup_receipt_invalid', self.health(
            SECOND_BRAIN_OFFHOST_BACKUP_BUCKET='different-bucket')['reasons'])
        good = self.state_value()
        bad_values = [dict(good, version=True), dict(good, extra='secret')]
        future = json.loads(json.dumps(good))
        future['last_success']['verified_at'] = (datetime.now(timezone.utc)+timedelta(days=1)).isoformat()
        bad_values.append(future)
        inconsistent = json.loads(json.dumps(good))
        inconsistent['last_attempt']['status'] = 'cleanup_pending'
        bad_values.append(inconsistent)
        for value in bad_values:
            with self.subTest(value=value):
                (self.state/'delivery-status.json').write_text(json.dumps(value))
                self.assertIn('offhost_backup_receipt_invalid', self.health()['reasons'])

    def test_cleanup_pending_keeps_verified_delivery_and_classification_reason(self):
        from second_brain_mcp.health_policy import classify_health
        self.deliver()
        self.write_backup('8765abcd')
        self.client.fail_delete = True
        self.deliver()
        health = self.health()
        self.assertTrue(health['delivery_fresh'])
        self.assertIn('offhost_backup_cleanup_pending', health['reasons'])
        classified = classify_health(retrieval_available=True, retrieval_fresh=True,
            pending_embeddings=0, missing_config=False, backup={'configured': False, 'offhost':health},
            slo_status='passing', connector_ok=True)
        self.assertEqual(classified['status'], 'degraded')
        self.assertTrue(classified['available'])
        self.assertIn('offhost_backup_cleanup_pending', classified['reasons'])

    def test_unconfigured_and_partial_configuration(self):
        from second_brain_mcp.backup_delivery_health import offhost_backup_health
        self.assertFalse(offhost_backup_health({})['configured'])
        self.assertIn('offhost_backup_config_invalid', offhost_backup_health(
            {'SECOND_BRAIN_OFFHOST_BACKUP_STATE_DIR': str(self.state)})['reasons'])

    def test_interrupted_upload_preserves_success_and_becomes_actionable(self):
        self.deliver()
        success = self.state_value()['last_success']
        with patch.object(self.client, 'get_bucket_versioning', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.deliver()
        value = self.state_value()
        self.assertEqual(value['last_success'], success)
        self.assertEqual(value['last_attempt']['status'], 'running')
        self.assertTrue(self.health()['attempt_in_progress'])
        value['last_attempt']['started_at'] = (datetime.now(timezone.utc)-timedelta(minutes=31)).isoformat()
        (self.state/'delivery-status.json').write_text(json.dumps(value))
        self.assertIn('offhost_backup_attempt_interrupted', self.health()['reasons'])

    def test_atomic_write_failure_keeps_receipt_and_never_starts_network(self):
        self.deliver()
        previous = (self.state/'delivery-status.json').read_bytes()
        self.client.events.clear()
        with patch('second_brain_mcp.backup_delivery_state.os.replace', side_effect=OSError('disk failed')):
            with self.assertRaises(OSError):
                self.deliver()
        self.assertEqual((self.state/'delivery-status.json').read_bytes(), previous)
        self.assertEqual(self.client.events, [])
        self.assertEqual(list(self.state.glob('.delivery-*')), [])

    def test_symlink_duplicate_and_oversized_receipts_are_not_read_as_evidence(self):
        self.deliver()
        path = self.state/'delivery-status.json'
        for raw in (b'{"version":1,"version":1}', b'[' * 8000 + b']' * 8000, b'x' * 16385):
            path.write_bytes(raw)
            self.assertIn('offhost_backup_receipt_invalid', self.health()['reasons'])
        path.unlink()
        path.symlink_to(self.root/'secret-sentinel')
        health = self.health()
        self.assertIn('offhost_backup_receipt_invalid', health['reasons'])
        self.assertNotIn('secret-sentinel', json.dumps(health))
