"""Version comparisons must change only the pinned model and preserve every gate."""
import copy
import json
import unittest
import tempfile
from pathlib import Path
from second_brain_mcp.typesafe_client import TypeSafeHttpClient, TypeSafeError
from scripts import eval_jev_version as candidate
from test_read_verification import ChoiceClient


class VersionEvaluationTests(unittest.TestCase):
    def case(self):
        return {'id': 'sample', 'split': 'holdout', 'expected': True,
                'query': 'What is the current policy?', 'as_of': '2026-10-20',
                'claim': {'text': 'Records are retained for thirty days.',
                          'citation_paths': ['wiki/source-0.md']},
                'documents': [{'path': f'wiki/source-{i}.md', 'text': text,
                    'sha256': candidate.sha256(text.encode()), 'metadata': {'privacy': 'personal'}}
                    for i, text in enumerate(['Records are retained for thirty days.'] +
                                             [f'Museum {i} opens at noon.' for i in range(19)])]}

    def test_candidate_changes_only_model_and_request_identity(self):
        case = candidate.freeze_case(self.case())
        old, new = case['plans'].values()
        self.assertEqual(old['hashes'], new['hashes'])
        self.assertEqual(len(old['tasks']), 3)
        for first, second in zip(old['tasks'], new['tasks'], strict=True):
            self.assertEqual(first['state'], second['state'])
            self.assertEqual(first['questions'], second['questions'])
            self.assertEqual(first['targets'], second['targets'])
            self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(new['model'], 'jev-1.14.0')

    def test_model_114_client_validates_actual_response_model(self):
        case = candidate.freeze_case(self.case())
        task = case['plans']['jev-1.14.0']['tasks'][0]
        result = ChoiceClient().evaluate(task['state'], task['questions'])
        result['model'] = 'jev-1.14.0'
        sent = []
        def transport(url, body, headers, timeout):
            sent.append(json.loads(body))
            return 200, {}, json.dumps(result).encode()
        client = TypeSafeHttpClient(api_key='test', model='jev-1.14.0', transport=transport)
        self.assertEqual(client.evaluate(task['state'], task['questions'])['model'], 'jev-1.14.0')
        self.assertEqual(sent[0]['model'], 'jev-1.14.0')
        result['model'] = 'jev-1.13.0'
        with self.assertRaises(TypeSafeError):
            client.evaluate(task['state'], task['questions'])

    def test_missing_receipt_and_low_score_never_pass(self):
        plan = candidate.freeze_case(self.case())['plans']['jev-1.14.0']
        receipts = {}
        for task in plan['tasks']:
            result = ChoiceClient().evaluate(task['state'], task['questions'])
            result['model'] = plan['model']
            receipts[task['id']] = {'request_sha256': task['id'], 'result': result}
        self.assertTrue(candidate.summarize(plan, receipts)['usable'])
        changed = copy.deepcopy(receipts)
        changed[plan['tasks'][-1]['id']]['result']['answers']['claim_0']['confidence'] = .94
        failed = candidate.summarize(plan, changed)
        self.assertFalse(failed['usable'])
        self.assertTrue(failed['coverage']['complete'])
        changed.pop(plan['tasks'][0]['id'])
        self.assertFalse(candidate.summarize(plan, changed)['coverage']['complete'])

    def test_production_config_stays_pinned(self):
        import os
        from unittest.mock import patch
        from second_brain_mcp.triage_config import TriageConfig
        with patch.dict(os.environ, {'SECOND_BRAIN_TRIAGE_MODEL': 'jev-1.14.0',
                                   'SECOND_BRAIN_TRIAGE_ENABLED': '1'}):
            config = TriageConfig.from_environment()
        self.assertTrue(config.enabled)
        self.assertEqual(config.model, 'jev-1.14.0')

    def test_disagreement_stays_unlabeled_and_incomplete_review_is_rejected(self):
        case = self.case()
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)/'packet.json'
            path.write_text(json.dumps({'cases':[case]}))
            row = {'id':case['id'],'label':'supported','rationale':'The cited rule is explicit.',
                   'reviewed_paths':[d['path'] for d in case['documents']],
                   'evidence':[{'path':'wiki/source-0.md','quote':case['documents'][0]['text']}]}
            first = {'reviewer_id':'a','packet_sha256':candidate.sha256(path.read_bytes()),'cases':[row]}
            second = copy.deepcopy(first)
            second['reviewer_id'] = 'b'
            second['cases'][0]['label'] = 'insufficient'
            cases, disputes = candidate.labeled_cases(path,[first,second])
            self.assertIsNone(cases[0]['expected'])
            self.assertEqual(len(disputes),1)
            second['cases'][0]['reviewed_paths'].pop()
            with self.assertRaises(ValueError): candidate.labeled_cases(path,[first,second])

    def test_report_retains_unattempted_cases_without_abstention_credit(self):
        case = candidate.freeze_case(self.case())
        with tempfile.TemporaryDirectory() as temporary:
            frozen = {'cases':[case],'source_root':temporary,'source_hashes':{},'disagreements':[]}
            report = candidate.report(frozen,{})
        self.assertEqual(len(report['rows']),2)
        self.assertFalse(report['production_eligible'])
        for metric in report['metrics'].values():
            self.assertEqual(metric['cases'],1)
            self.assertEqual(metric['incomplete_cases'],1)
            self.assertEqual(metric['correct'],0)
            self.assertEqual(metric['useful_abstentions'],0)

    def test_malformed_receipt_remains_failure_in_report(self):
        case = candidate.freeze_case(self.case())
        task = case['plans']['jev-1.14.0']['tasks'][0]
        with tempfile.TemporaryDirectory() as temporary:
            frozen = {'cases':[case],'source_root':temporary,'source_hashes':{},'disagreements':[]}
            result = candidate.report(frozen,{task['id']:{'request_sha256':task['id'],
                                                       'result':{'model':'jev-1.14.0'}}})
        self.assertEqual(len(result['rows']),2)
        self.assertEqual(result['failures'],1)
        self.assertEqual(result['unknown_usage_attempts'],1)
        self.assertEqual(result['input_tokens'],0)
        self.assertFalse(any(row['result']['usable'] for row in result['rows']))
