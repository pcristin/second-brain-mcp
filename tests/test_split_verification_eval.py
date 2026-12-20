import importlib.util
import tempfile
import unittest
from pathlib import Path


class SplitEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('scripts.eval_split_verification'),
                             'paired evaluation runner missing')
        from scripts import eval_split_verification
        self.module = eval_split_verification

    def test_metrics_distinguish_wrong_answers_and_two_kinds_of_abstention(self):
        rows = [{'expected': expected, 'result': {'usable': actual, 'coverage': {'complete': True}},
                 'arm': 'split', 'split': 'held_out'} for expected, actual in
                [(True, True), (True, False), (False, False), (False, True)]]
        metrics = self.module.metrics(rows)['held_out/split']
        self.assertEqual(metrics['incorrect_acceptances'], 1)
        self.assertEqual(metrics['unnecessary_abstentions'], 1)
        self.assertEqual(metrics['useful_abstentions'], 1)
        self.assertEqual(metrics['correct'], 2)

    def test_frozen_fixture_has_both_labels_in_both_splits_and_all_plans_cover_sources(self):
        from second_brain_mcp.split_verification import summarize
        from test_split_verification import replies
        fixture = self.module.load_fixture(self.module.FIXTURE)
        with tempfile.TemporaryDirectory() as directory:
            frozen = self.module.freeze_fixture(fixture, Path(directory))
            for split in ('development', 'held_out'):
                self.assertEqual({c['expected'] for c in frozen['cases'] if c['split'] == split}, {True, False})
            for case in frozen['cases']:
                for plan in case['plans'].values():
                    self.assertTrue(summarize(plan, replies(plan))['coverage']['complete'])
                    self.assertEqual(set(plan['hashes']), set(case['hashes']))

    def test_a_completed_failed_attempt_is_reused_without_calling_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'receipt.json'
            count = []
            def attempt():
                count.append(1)
                return {'request_sha256': 'abc', 'failure': 'provider_unavailable'}
            first = self.module.once(path, 'abc', attempt)
            second = self.module.once(path, 'abc', attempt)
            self.assertEqual(first, second)
            self.assertEqual(count, [1])

    def test_interrupted_attempt_is_not_automatically_resampled(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'receipt.json'
            def attempt():
                raise RuntimeError('interrupted')
            with self.assertRaises(RuntimeError):
                self.module.once(path, 'abc', attempt)
            result = self.module.once(path, 'abc', lambda: self.fail('must not rerun'))
            self.assertEqual(result['failure'], 'attempt_interrupted')

    def test_operational_failure_is_not_a_successful_semantic_abstention(self):
        rows = [{'expected': False, 'result': {'usable': False, 'coverage': {'complete': False}},
                 'arm': 'split', 'split': 'held_out'}]
        group = self.module.metrics(rows)['held_out/split']
        self.assertEqual(group['correct'], 0)
        self.assertEqual(group['useful_abstentions'], 0)
        self.assertEqual(group['incomplete_cases'], 1)

    def test_resume_binding_includes_gate_and_validation_dependencies(self):
        self.assertTrue(hasattr(self.module, 'implementation_hashes'), 'full dependency binding missing')
        hashes = self.module.implementation_hashes()
        for name in ('read_verification', 'typesafe_client', 'project_state_plan', 'trust_policy'):
            self.assertIn('second_brain_mcp/' + name + '.py', hashes)

    def test_changed_real_source_is_detected_before_evaluation(self):
        self.assertTrue(hasattr(self.module, 'sources_unchanged'), 'source revalidation missing')
        from second_brain_mcp.project_catalog import sha256
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root / 'wiki').mkdir()
            path = root / 'wiki/policy.md'; path.write_text('Original')
            frozen = {'source_root': directory, 'cases': [{'hashes': {'wiki/policy.md': sha256(path.read_bytes())}}]}
            self.assertTrue(self.module.sources_unchanged(frozen))
            path.write_text('Changed')
            self.assertFalse(self.module.sources_unchanged(frozen))
