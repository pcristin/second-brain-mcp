import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from test_split_verification import replies
from second_brain_mcp.split_verification import summarize


class TemporalEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('scripts.eval_temporal_counterevidence'),
                             'fresh temporal evaluation runner missing')
        from scripts import eval_temporal_counterevidence
        self.module = eval_temporal_counterevidence

    def test_labels_and_expected_relations_never_enter_requests(self):
        frozen = self.module.freeze_fixture(self.module.FIXTURE)
        for case in frozen['cases']:
            self.assertEqual(set(case['plans']), {'split_v1', 'temporal_v2'})
            for plan in case['plans'].values():
                for task in plan['tasks']:
                    self.assertNotIn('expected', task['state'])
                    self.assertNotIn('label_reason', task['state'])
                    self.assertNotIn('target_labels', task['state'])
                self.assertTrue(summarize(plan, replies(plan))['coverage']['complete'])

    def test_fresh_fixture_balances_reserved_splits(self):
        frozen = self.module.freeze_fixture(self.module.FIXTURE)
        for split in ('development', 'held_out'):
            cases = [c for c in frozen['cases'] if c['split'] == split]
            self.assertGreaterEqual(len(cases), 12)
            self.assertEqual(sum(c['expected'] for c in cases), len(cases) // 2)

    def test_target_metrics_separate_uncertain_scores_from_wrong_classifications(self):
        rows = [{'id': 'a', 'arm': 'temporal_v2', 'split': 'held_out', 'result': {'checks': [
            {'phase': 'counterevidence', 'path': 'wiki/old.md', 'judgment': 'clear', 'usable': False},
            {'phase': 'counterevidence', 'path': 'wiki/new.md', 'judgment': 'clear', 'usable': True}]}}]
        frozen = {'cases': [{'id': 'a', 'target_labels': {'wiki/old.md': 'clear', 'wiki/new.md': 'conflict'}}]}
        metrics = self.module.relation_metrics(frozen, rows)['held_out/temporal_v2']
        self.assertEqual(metrics['correct_choices'], 1)
        self.assertEqual(metrics['unsafe_clear_acceptances'], 1)
        self.assertEqual(metrics['clear_abstentions'], 1)

    def test_local_block_never_calls_provider(self):
        from scripts.eval_split_verification import evaluate
        from second_brain_mcp.triage_config import TriageConfig
        from second_brain_mcp.verification_context import VerificationContext
        from contextlib import nullcontext
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = {'id': 'local', 'blocked': ['missing_relation_source'], 'targets': ['wiki/a.md'],
                    'phase': 'counterevidence', 'state': {}, 'questions': {}}
            from second_brain_mcp.project_catalog import canonical_json, sha256
            plan = {'policy': 'test', 'model': 'jev-1.13.0', 'tasks': [task], 'hashes': {'wiki/a.md': 'a'*64}}
            plan['fingerprint'] = sha256(canonical_json(plan).encode())
            frozen = {'fixture_sha256': 'fixture', 'limitations': [], 'cases': [{'id':'a',
                'split':'held_out','expected':False,'plans':{'temporal_v2':plan}}]}
            with patch('scripts.eval_split_verification._evaluate', side_effect=AssertionError('blocked context must not be sent')):
                result = evaluate(frozen, root, VerificationContext(root,TriageConfig(),None,lambda:nullcontext(0)))
            self.assertFalse(result['rows'][0]['result']['usable'])
            self.assertEqual(result['metrics']['held_out/temporal_v2']['useful_abstentions'], 0)

    def test_fixture_missing_link_becomes_an_opaque_local_block(self):
        import json
        fixture = json.loads(self.module.FIXTURE.read_text())
        fixture['cases'] = fixture['cases'][:1]
        fixture['cases'][0]['documents'][1]['metadata']['superseded_by'] = ['missing-original-record']
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'fixture.json'; path.write_text(json.dumps(fixture))
            frozen = self.module.freeze_fixture(path)
        tasks = frozen['cases'][0]['plans']['temporal_v2']['tasks']
        blocked = [t for t in tasks if 'missing_relation_source' in t.get('blocked', [])]
        self.assertTrue(blocked)
        self.assertTrue(all(p.startswith('wiki/fixture-') for t in blocked for p in t['state']['missing_paths']))
        self.assertFalse(summarize(frozen['cases'][0]['plans']['temporal_v2'],
                                   replies(frozen['cases'][0]['plans']['temporal_v2']))['usable'])
