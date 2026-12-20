"""Bounded initial checks must not be starved by an earlier large claim."""
import json
import os
import time
from datetime import datetime, timezone
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from test_read_verification import ChoiceClient
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault
from second_brain_mcp.project_state import indexed_verification
from second_brain_mcp.project_state_worker import advance
from second_brain_mcp.project_state_store import ProjectStateStore, PREFIX
from second_brain_mcp.project_catalog import canonical_json


class ProjectSchedulingTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'})
        env.start()
        self.addCleanup(env.stop)
        self.client = ChoiceClient()
        self.vault = Vault(self.root, typesafe_client=self.client,
                           triage_config=TriageConfig(enabled=True, credential_fingerprint='test'))
        self.paths = [f'wiki/context-{i}.md' for i in range(20)]
        for path in self.paths:
            self.write(path, '---\nprivacy: personal\n---\nProject evidence.\n')
        self.claims = [{'text': text, 'citation_paths': self.paths[:1]} for text in
                       ('First supported policy.', 'Second supported policy.', 'unsupported assertion')]

    def view(self):
        return indexed_verification(self.vault, query='Project state', as_of='2026-10-20',
                                    claims=self.claims, paths=self.paths)

    def test_initial_check_reaches_every_claim_before_earlier_second_batch(self):
        self.view()
        for _ in self.claims:
            advance(self.vault, max_batches=1)
        result = self.view()
        self.assertEqual([state['claims'][0]['text'] for state, _ in self.client.calls],
                         [claim['text'] for claim in self.claims])
        self.assertEqual([d['completed_batches'] for d in result['diagnostics']['claims']], [1, 1, 1])
        self.assertFalse(any(claim['usable'] for claim in result['claims']))
        self.assertEqual(result['claims'][2]['judgment'], 'insufficient')

    def test_after_initial_checks_finishes_first_claim_without_changing_coverage(self):
        self.view()
        advance(self.vault, max_batches=5)
        result = self.view()
        self.assertEqual([claim['usable'] for claim in result['claims']], [True, False, False])
        self.assertEqual(result['diagnostics']['claims'][0]['coverage'],
                         {'requested_sources': 20, 'examined_sources': 20, 'complete': True})
        advance(self.vault, max_batches=20)
        final = self.view()
        self.assertEqual([claim['usable'] for claim in final['claims']], [True, True, False])
        # Both accepted claims saw all sources; the rejected one stops at one.
        for index in (0, 1):
            seen = {d['path'] for state, _ in self.client.calls
                    if state['claims'][0]['text'] == self.claims[index]['text'] for d in state['sources']}
            self.assertEqual(seen, set(self.paths))
        self.assertEqual(len(self.client.calls), 7)

    def test_rejection_and_waiting_are_distinct_processing_states(self):
        self.view()
        advance(self.vault, max_batches=3)
        details = self.view()['diagnostics']['claims']
        self.assertEqual(details[0].get('processing_state'), 'pending')
        self.assertEqual(details[2].get('processing_state'), 'stopped_after_rejection')
        self.assertFalse(details[2]['coverage']['complete'])
        self.assertEqual(details[2].get('remaining_batches'), 2)

    def test_provider_failure_does_not_poison_completed_or_rejected_claim_diagnostics(self):
        self.view()
        advance(self.vault, max_batches=5)
        store = ProjectStateStore(self.root)
        with store.store.transaction() as db:
            row = db.execute('SELECT key,value FROM state WHERE key GLOB ?', (PREFIX+'*',)).fetchone()
            record = json.loads(row['value'])
            record.update(status='blocked', reason='provider_rate_limit', attempts=5)
            db.execute('UPDATE state SET value=? WHERE key=?', (canonical_json(record), row['key']))
        result = self.view()
        accepted, pending, rejected = result['diagnostics']['claims']
        self.assertTrue(result['claims'][0]['usable'])
        self.assertEqual(accepted['reasons'], [])
        self.assertEqual(accepted['warnings'], [])
        self.assertEqual(accepted.get('processing_state'), 'complete')
        self.assertIn('provider_rate_limit', pending['warnings'])
        self.assertEqual(pending.get('processing_state'), 'blocked')
        self.assertNotIn('verification_unavailable', rejected['reasons'])
        self.assertNotIn('provider_rate_limit', rejected['warnings'])
        self.assertEqual(rejected.get('processing_state'), 'stopped_after_rejection')

    def test_restart_uses_stored_progress_for_initial_pass(self):
        self.view()
        advance(self.vault, max_batches=1)
        self.vault = Vault(self.root, typesafe_client=self.client,
                           triage_config=self.vault.triage_config)
        advance(self.vault, max_batches=1)
        self.assertEqual([state['claims'][0]['text'] for state, _ in self.client.calls],
                         [self.claims[0]['text'], self.claims[1]['text']])

    def test_retry_wait_keeps_completed_claim_clean(self):
        self.view()
        advance(self.vault, max_batches=5)
        from second_brain_mcp.typesafe_client import TypeSafeError
        self.client.fail = TypeSafeError('rate_limit')
        advance(self.vault, max_batches=1)
        result = self.view()
        details = result['diagnostics']['claims']
        self.assertTrue(result['claims'][0]['usable'])
        self.assertEqual(details[0]['warnings'], [])
        self.assertEqual(details[1].get('processing_state'), 'retry_wait')
        self.assertIn('provider_rate_limit', details[1]['warnings'])
        before = len(self.client.calls)
        advance(self.vault, max_batches=10)
        self.assertEqual(len(self.client.calls), before)

    def fail_second_claim(self, code='invalid_response'):
        from second_brain_mcp.typesafe_client import TypeSafeError
        original = self.client.evaluate
        def evaluate(state, questions):
            result = original(state, questions)
            if state['claims'][0]['text'] == self.claims[1]['text']:
                raise TypeSafeError(code, detail='selected_choice')
            return result
        self.client.evaluate = evaluate

    def test_malformed_response_isolated_while_independent_claim_finishes(self):
        self.fail_second_claim()
        self.view()
        advance(self.vault, max_batches=20)
        result = self.view()
        self.assertTrue(result['claims'][0]['usable'])
        self.assertEqual(result['claims'][2]['judgment'], 'insufficient')
        self.assertEqual(result['diagnostics']['claims'][1].get('processing_state'), 'retry_wait')
        self.assertEqual(result['diagnostics']['claims'][1]['coverage']['examined_sources'], 0)
        failed = result['diagnostics']['claims'][1]['failed_batches']
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]['batch_index'], 0)
        self.assertEqual(failed[0]['attempts'], 1)
        self.assertEqual(failed[0]['code'], 'provider_invalid_answer')
        self.assertEqual(len(self.client.calls), 5)

    def test_rate_limit_still_uses_shared_backoff(self):
        self.fail_second_claim('rate_limit')
        self.view()
        advance(self.vault, max_batches=20)
        result = self.view()
        self.assertFalse(any(claim['usable'] for claim in result['claims']))
        self.assertEqual(len(self.client.calls), 2)
        self.assertEqual(result['progress']['state'], 'retry_wait')
        advance(self.vault, max_batches=20)
        self.assertEqual(len(self.client.calls), 2)

    def test_five_malformed_attempts_are_terminal_without_losing_valid_claim(self):
        self.fail_second_claim()
        self.view()
        start = time.time()
        for elapsed in (0, 61, 182, 423, 904):
            with patch('time.time', return_value=start+elapsed), \
                 patch('second_brain_mcp.read_verification.datetime', wraps=datetime) as clock:
                clock.now.return_value = datetime.fromtimestamp(start+elapsed, timezone.utc)
                advance(self.vault, max_batches=20)
        result = self.view()
        self.assertTrue(result['claims'][0]['usable'])
        self.assertFalse(result['claims'][1]['usable'])
        self.assertEqual(result['diagnostics']['claims'][1].get('processing_state'), 'blocked')
        self.assertIn('provider_invalid_answer', result['diagnostics']['claims'][1]['warnings'])
        attempts = sum(state['claims'][0]['text'] == self.claims[1]['text']
                       for state, _ in self.client.calls)
        self.assertEqual(attempts, 5)
        before = len(self.client.calls)
        advance(self.vault, max_batches=20)
        self.assertEqual(len(self.client.calls), before)

    def test_new_source_preserves_malformed_batch_backoff_and_restart_progress(self):
        self.fail_second_claim()
        self.view()
        advance(self.vault, max_batches=20)
        added = 'wiki/new-evidence.md'
        self.write(added, 'New context.')
        self.paths.append(added)
        self.view()
        self.vault = Vault(self.root, typesafe_client=self.client,
                           triage_config=self.vault.triage_config)
        advance(self.vault, max_batches=20)
        result = self.view()
        self.assertTrue(result['claims'][0]['usable'])
        self.assertEqual(result['diagnostics']['claims'][0]['coverage']['examined_sources'], 21)
        self.assertEqual(result['diagnostics']['claims'][1].get('processing_state'), 'retry_wait')
        self.assertEqual(sum(state['claims'][0]['text'] == self.claims[1]['text']
                             for state, _ in self.client.calls), 1)

    def test_recovered_response_still_requires_entire_evidence_set(self):
        self.fail_second_claim()
        self.view()
        advance(self.vault, max_batches=20)
        self.client.evaluate = ChoiceClient.evaluate.__get__(self.client)
        future = time.time() + 61
        with patch('time.time', return_value=future), \
             patch('second_brain_mcp.read_verification.datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime.fromtimestamp(future, timezone.utc)
            advance(self.vault, max_batches=1)
            detail = self.view()['diagnostics']['claims'][1]
            self.assertEqual(detail['failed_batches'], [])
            self.assertEqual(detail['completed_batches'], 1)
            self.assertFalse(self.view()['claims'][1]['usable'])
            advance(self.vault, max_batches=20)
            result = self.view()
        self.assertTrue(result['claims'][1]['usable'])
        self.assertEqual(result['diagnostics']['claims'][1]['coverage']['examined_sources'], 20)

    def test_corrupt_failure_metadata_is_discarded_not_certified(self):
        from copy import deepcopy
        from second_brain_mcp.project_state_store import _decode_record
        self.fail_second_claim()
        self.view()
        advance(self.vault, max_batches=20)
        store = ProjectStateStore(self.root)
        with store.store.connection() as db:
            row = db.execute('SELECT value FROM state WHERE key GLOB ?', (PREFIX+'*',)).fetchone()
            record = json.loads(row['value'])
        self.assertIsNotNone(_decode_record(canonical_json(record)))
        for field, value in [('attempts', 6), ('attempts', True), ('not_before', -1),
                             ('expires', 0), ('as_of', 'not a date'), ('code', 'provider_rate_limit')]:
            with self.subTest(field=field, value=value):
                broken = deepcopy(record)
                failed = next(task for task in broken['tasks'] if task.get('failure'))
                failed['failure'][field] = value
                self.assertIsNone(_decode_record(canonical_json(broken)))

    def test_http_error_still_uses_shared_backoff(self):
        from second_brain_mcp.typesafe_client import TypeSafeHttpClient
        calls = []
        def transport(*args):
            calls.append(True)
            return 404, {}, b''
        self.vault = Vault(self.root, triage_config=self.vault.triage_config,
                           typesafe_client=TypeSafeHttpClient(api_key='test', transport=transport))
        self.view()
        advance(self.vault, max_batches=20)
        result = self.view()
        self.assertEqual(len(calls), 1)
        self.assertEqual(result['progress']['state'], 'retry_wait')
        self.assertIn('provider_invalid_response', result['warnings'])
        self.assertTrue(all(not d['failed_batches'] for d in result['diagnostics']['claims']))

    def test_legacy_unclassified_failure_keeps_shared_exhaustion(self):
        self.view()
        advance(self.vault, max_batches=1)
        store = ProjectStateStore(self.root)
        with store.store.transaction() as db:
            row = db.execute('SELECT key,value FROM state WHERE key GLOB ?', (PREFIX+'*',)).fetchone()
            record = json.loads(row['value'])
            record.update(status='blocked', reason='provider_invalid_response', attempts=5)
            db.execute('UPDATE state SET value=? WHERE key=?', (canonical_json(record), row['key']))
        self.view()
        advance(self.vault, max_batches=20)
        self.assertEqual(len(self.client.calls), 1)
        self.assertEqual(self.view()['progress']['state'], 'blocked')
