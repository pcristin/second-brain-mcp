"""Diagnostics explain existing gates without participating in acceptance."""
import copy
import os
from unittest.mock import patch
import jsonschema
from triage_test_support import GitVaultTestCase
from test_read_verification import ChoiceClient
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault
from second_brain_mcp.read_verification_views import verified_briefing
from second_brain_mcp.project_state_worker import advance
from second_brain_mcp.tool_contracts_updates import BRIEFING_VERIFICATION_SCHEMA
from second_brain_mcp.judgment_contracts import VERIFICATION_OUTPUT_SCHEMA


class VerificationInspectionTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'})
        env.start()
        self.addCleanup(env.stop)
        self.client = ChoiceClient()
        self.vault = Vault(self.root, typesafe_client=self.client,
                           triage_config=TriageConfig(enabled=True, credential_fingerprint='test'))
        self.paths = ['wiki/new.md'] + [f'wiki/context-{i}.md' for i in range(19)]
        for path in self.paths:
            self.write(path, '---\nprivacy: personal\n---\nAtlas was deployed.\n')

    def verify(self, text='Atlas was deployed.'):
        result = self.vault.verify_answer(query='Atlas deployment', evidence_paths=self.paths[:2],
            claims=[{'text': text, 'citation_paths': self.paths[:1]}], as_of='2026-10-19')
        jsonschema.validate(result, VERIFICATION_OUTPUT_SCHEMA)
        return result

    def view(self, *, bad_hash=False, texts=None, expected_generation=None):
        data = {'current_decisions': [
            {'text': text, 'citation_ids': ['a'*64], 'kind': 'decision', 'effective_at': ''}
            for text in (texts or ['Atlas was deployed.'])], 'next_actions': [],
            'warnings': [], 'coverage': {'truncated': False},
            'citations': [{'id': 'a'*64, 'path': self.paths[0],
                          'content_sha256': '0'*64 if bad_hash else self.hash(self.paths[0])}]}
        result = verified_briefing(self.vault, data, 'Atlas deployment', '2026-10-19',
                                  context_paths=self.paths, expected_generation=expected_generation)
        jsonschema.validate(result['verification'], BRIEFING_VERIFICATION_SCHEMA)
        return result

    def test_insufficient_is_reported_without_inventing_a_counterexample(self):
        result = self.verify('unsupported deployment assertion')
        self.assertFalse(result['claims'][0]['usable'])
        self.assertIn('diagnostics', result)
        detail = result['diagnostics']['claims'][0]
        self.assertEqual(detail['reasons'], ['reported_insufficient_evidence'])
        batch = detail['blocking_batches'][0]
        self.assertEqual(batch['evidence_paths'], self.paths[:2])
        self.assertEqual(batch['confidence'], .99)
        self.assertEqual(batch['request_sha256'], result['request_sha256'])
        self.assertEqual(result['diagnostics']['attribution'], 'batch_only')

    def test_excluded_requested_source_is_not_attributed_to_the_provider_batch(self):
        self.write(self.paths[1], '---\nprivacy: sensitive\n---\nPrivate context.')
        result = self.verify('unsupported assertion')
        detail = result['diagnostics']['claims'][0]
        self.assertFalse(detail['coverage']['complete'])
        self.assertEqual(detail['coverage']['requested_sources'], 2)
        self.assertEqual(detail['blocking_batches'][0]['evidence_paths'], [self.paths[0]])

    def test_claim_and_applicability_score_failures_are_distinct(self):
        original = self.client.evaluate
        def evaluate(*args):
            result = original(*args)
            result['answers']['claim_0']['confidence'] = .94
            result['answers']['citation_0']['confidence'] = .59
            return result
        self.client.evaluate = evaluate
        result = self.verify()
        self.assertFalse(result['claims'][0]['usable'])
        self.assertIn('diagnostics', result)
        reasons = result['diagnostics']['claims'][0]['reasons']
        self.assertIn('claim_confidence_below_threshold', reasons)
        self.assertIn('citation_confidence_below_threshold', reasons)
        self.assertNotIn('reported_contradiction', reasons)

    def test_probability_floor_remains_enforced_at_boundary(self):
        original = self.client.evaluate
        for probability, accepted in ((.949, False), (.95, True)):
            with self.subTest(probability=probability):
                def evaluate(*args):
                    result = original(*args)
                    result['answers']['claim_0'].update(confidence=.95,
                        probabilities={'supported': probability, 'contradicted': 0.,
                                       'insufficient': 1-probability})
                    return result
                self.client.evaluate = evaluate
                result = self.verify(f'Atlas deployment at boundary {probability}')
                self.assertEqual(result['claims'][0]['usable'], accepted)
                self.assertIn('diagnostics', result)
                self.assertEqual('claim_probability_below_threshold' in
                                 result['diagnostics']['claims'][0]['reasons'], not accepted)

    def test_project_diagnostics_keep_full_coverage_and_identify_late_batch(self):
        original = self.client.evaluate
        def evaluate(state, questions):
            result = original(state, questions)
            if self.paths[-1] in [d['path'] for d in state['sources']]:
                result['answers']['claim_0'].update(choice='contradicted',
                    probabilities={'supported': 0., 'contradicted': 1., 'insufficient': 0.})
            return result
        self.client.evaluate = evaluate
        self.view()
        advance(self.vault, max_batches=20)
        result = self.view()
        self.assertEqual(result['current_decisions'], [])
        self.assertIn('diagnostics', result['verification'])
        detail = result['verification']['diagnostics']['claims'][0]
        self.assertEqual(detail['coverage'], {'requested_sources': 20, 'examined_sources': 20,
                                             'complete': True})
        self.assertEqual(detail['completed_batches'], 3)
        self.assertEqual(detail['blocking_batches'][0]['batch_index'], 2)
        self.assertIn(self.paths[-1], detail['blocking_batches'][0]['evidence_paths'])
        self.assertEqual(detail['reasons'], ['reported_contradiction'])
        self.assertEqual(result['verification']['withheld_items'][0]['verification_claim_index'], 0)
        before = len(self.client.calls)
        self.assertEqual(result['verification']['diagnostics'], self.view()['verification']['diagnostics'])
        self.assertEqual(len(self.client.calls), before)

    def test_early_rejection_reports_unexamined_evidence_without_running_more_calls(self):
        self.view(texts=['unsupported assertion'])
        advance(self.vault, max_batches=20)
        result = self.view(texts=['unsupported assertion'])
        self.assertIn('diagnostics', result['verification'])
        detail = result['verification']['diagnostics']['claims'][0]
        self.assertEqual(detail['completed_batches'], 1)
        self.assertEqual(detail['total_batches'], 3)
        self.assertEqual(detail['coverage']['examined_sources'], 8)
        self.assertFalse(detail['coverage']['complete'])
        self.assertIn('incomplete_processing', detail['reasons'])
        self.assertEqual(len(self.client.calls), 1)

    def test_stale_citation_and_snapshot_race_explain_final_withholding(self):
        self.view()
        advance(self.vault, max_batches=20)
        for options, reason in (({'bad_hash': True}, 'citation_snapshot_mismatch'),
                                ({'expected_generation': -1}, 'source_changed')):
            with self.subTest(reason=reason):
                result = self.view(**options)
                self.assertFalse(result['verification']['claims'][0]['usable'])
                self.assertIn('diagnostics', result['verification'])
                self.assertIn(reason, result['verification']['diagnostics']['claims'][0]['reasons'])

    def test_unselected_claims_are_identified_without_guessing_a_verdict(self):
        result = self.view(texts=['Atlas was deployed.'] * 7)
        withheld = result['verification']['withheld_items']
        self.assertIn('withholding_reasons', withheld[-1])
        self.assertEqual(withheld[-1]['withholding_reasons'], ['not_selected_for_verification'])
        self.assertNotIn('verification_claim_index', withheld[-1])

    def test_unavailable_verification_is_not_described_as_counterevidence(self):
        from second_brain_mcp.typesafe_client import TypeSafeError
        self.client.fail = TypeSafeError('transient')
        result = self.verify()
        self.assertFalse(result['claims'][0]['usable'])
        self.assertIn('diagnostics', result)
        self.assertIn('verification_unavailable', result['diagnostics']['claims'][0]['reasons'])
        self.assertNotIn('reported_contradiction', result['diagnostics']['claims'][0]['reasons'])

    def test_projection_bounds_details_without_hiding_failure_or_coverage_counts(self):
        from second_brain_mcp.project_state import projection
        result = self.verify('unsupported assertion')
        # Historical/reused records can contain more than the first failed task.
        # All must be counted, even when the wire representation is bounded.
        paths = [f'wiki/batch-{i}.md' for i in range(25)]
        tasks = []
        for path in paths:
            batch = copy.deepcopy(result)
            batch['sources'] = [{'path': path, 'content_sha256': 'a'*64}]
            tasks.append({'claim': 0, 'paths': [path], 'result': batch})
        record = {'claims': result['claims'], 'tasks': tasks, 'status': 'complete',
                  'paths': paths, 'hashes': dict.fromkeys(paths, 'a'*64), 'reason': '',
                  'model': 'jev-1.13.0', 'fingerprint': 'b'*64, 'as_of': '2026-10-19'}
        before = copy.deepcopy(record)
        projected = projection(record, paths)
        detail = projected['diagnostics']['claims'][0]
        self.assertEqual(detail['blocking_batch_count'], 25)
        self.assertEqual(len(detail['blocking_batches']), 20)
        self.assertTrue(detail['blocking_batches_truncated'])
        self.assertEqual(detail['coverage']['examined_sources'], 25)
        self.assertFalse(projected['claims'][0]['usable'])
        self.assertEqual(record, before)
