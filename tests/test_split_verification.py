"""Acceptance gates for the evaluation-only split verifier."""
import copy
import importlib.util
import unittest


def document(path, text):
    from second_brain_mcp.project_catalog import sha256
    return {'path': path, 'text': text, 'sha256': sha256(text.encode()),
            'metadata': {'privacy': 'personal'}}


def replies(plan):
    results = {}
    for task in plan['tasks']:
        answers = {}
        for key, question in task['questions'].items():
            choice = 'clear' if key.startswith('counter_') else (
                'supported' if key.startswith('claim_') else 'relevant')
            answers[key] = {'type': 'choice', 'choice': choice, 'confidence': .99,
                'probabilities': {c: float(c == choice) for c in question['criteria']}}
        results[task['id']] = {'request_sha256': task['id'], 'result': {
            'model': plan['model'], 'answers': answers, 'usage': {'input_tokens': 100}}}
    return results


class SplitVerificationTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.split_verification'),
                             'separate support/counterevidence verifier is missing')
        from second_brain_mcp import split_verification
        self.module = split_verification
        self.docs = [document('wiki/policy.md', 'Atlas retains one backup.')] + [
            document(f'wiki/context-{i}.md', f'Unrelated event {i}.') for i in range(15)]
        self.claim = {'text': 'Atlas retains one backup.', 'citation_paths': ['wiki/policy.md']}

    def plan(self, **kwargs):
        return self.module.build_plan(documents=self.docs, claim=self.claim,
            query='State of Atlas', as_of='2026-10-19T12:00:00Z', model='jev-1.13.0', **kwargs)

    def test_positive_support_is_checked_once_and_every_counter_source_is_checked(self):
        plan = self.plan()
        support = [t for t in plan['tasks'] if t['phase'] == 'support']
        self.assertEqual(len(support), 1)
        self.assertEqual([d['path'] for d in support[0]['state']['sources']], ['wiki/policy.md'])
        targets = [p for t in plan['tasks'] if t['phase'] == 'counterevidence' for p in t['targets']]
        self.assertCountEqual(targets, [d['path'] for d in self.docs[1:]])
        self.assertEqual(len(targets), len(set(targets)))
        for task in plan['tasks'][1:]:
            self.assertNotIn('claim_0', task['questions'])
            self.assertLessEqual(len(task['state']['sources']), 8)
        result = self.module.summarize(plan, replies(plan))
        self.assertTrue(result['usable'])
        self.assertTrue(result['coverage']['complete'])
        self.assertEqual(result['coverage']['examined_sources'], 16)

    def test_low_support_or_probability_and_low_citation_still_withhold(self):
        plan = self.plan()
        for question, field, value in [('claim_0', 'confidence', .94),
                ('claim_0', 'probabilities', {'supported': .94, 'contradicted': .03, 'insufficient': .03}),
                ('citation_0', 'confidence', .59)]:
            results = replies(plan)
            results[plan['tasks'][0]['id']]['result']['answers'][question][field] = value
            self.assertFalse(self.module.summarize(plan, results)['usable'])

    def test_counter_uncertainty_or_conflict_never_disappears_in_aggregation(self):
        plan = self.plan()
        for choice, score in [('clear', .94), ('conflict', .99), ('unresolved', .99)]:
            results = replies(plan)
            answer = results[plan['tasks'][-1]['id']]['result']['answers']['counter_0']
            answer.update(choice=choice, confidence=score,
                probabilities={c: float(c == choice) for c in answer['probabilities']})
            result = self.module.summarize(plan, results)
            self.assertFalse(result['usable'])
            self.assertTrue(result['coverage']['complete'])
            self.assertEqual(result['blockers'][0]['phase'], 'counterevidence')
            self.assertEqual(result['blockers'][0]['path'], plan['tasks'][-1]['targets'][0])

    def test_counter_probability_floor_is_independent_of_confidence(self):
        plan = self.plan(); receipts = replies(plan)
        answer = receipts[plan['tasks'][-1]['id']]['result']['answers']['counter_0']
        answer['probabilities'] = {'clear': .94, 'conflict': .03, 'unresolved': .03}
        self.assertFalse(self.module.summarize(plan, receipts)['usable'])

    def test_byte_limit_splits_large_documents_without_losing_coverage(self):
        self.docs = [self.docs[0], *[document(f'wiki/large-{i}.md', 'Unrelated prose. ' * 600)
                                  for i in range(12)]]
        plan = self.plan()
        self.assertGreater(len(plan['tasks']), 3)
        self.assertTrue(all(t['bytes'] <= 48000 for t in plan['tasks']))
        self.assertTrue(self.module.summarize(plan, replies(plan))['coverage']['complete'])

    def test_missing_malformed_and_wrong_request_results_fail_closed(self):
        plan = self.plan()
        for mutation in ('missing', 'wrong_request', 'wrong_model', 'missing_answer', 'nan'):
            results = replies(plan); key = plan['tasks'][-1]['id']
            if mutation == 'missing': del results[key]
            elif mutation == 'wrong_request': results[key]['request_sha256'] = 'different'
            elif mutation == 'wrong_model': results[key]['result']['model'] = 'other'
            elif mutation == 'missing_answer': results[key]['result']['answers'].pop('counter_0')
            else: results[key]['result']['answers']['counter_0']['confidence'] = float('nan')
            result = self.module.summarize(plan, results)
            self.assertFalse(result['usable'], mutation)
            self.assertFalse(result['coverage']['complete'], mutation)

    def test_exact_boundary_is_accepted_without_rounding(self):
        plan = self.plan(); results = replies(plan)
        for receipt in results.values():
            for answer in receipt['result']['answers'].values():
                answer['confidence'] = .95
                others = [c for c in answer['probabilities'] if c != answer['choice']]
                answer['probabilities'] = {c: (.95 if c == answer['choice'] else .05 / len(others))
                    for c in answer['probabilities']}
        self.assertTrue(self.module.summarize(plan, results)['usable'])

    def test_source_and_time_changes_change_request_identity(self):
        plan = self.plan()
        self.docs[-1] = document(self.docs[-1]['path'], 'Atlas now retains thirty backups.')
        changed = self.plan()
        self.assertEqual(plan['tasks'][0]['id'], changed['tasks'][0]['id'])
        self.assertNotEqual(plan['tasks'][-1]['id'], changed['tasks'][-1]['id'])
        self.assertFalse(self.module.summarize(changed, replies(plan))['usable'])

    def test_excluded_duplicate_or_missing_sources_and_oversize_never_reduce_coverage(self):
        for kind in ('sensitive', 'external', 'missing', 'duplicate', 'oversize'):
            with self.subTest(kind=kind):
                docs = copy.deepcopy(self.docs)
                if kind == 'sensitive': docs[-1]['metadata']['privacy'] = 'sensitive'
                if kind == 'external': docs[-1]['metadata']['trust_zone'] = 'external'
                if kind == 'missing': docs.pop(0)
                if kind == 'duplicate': docs.append(docs[-1])
                if kind == 'oversize': docs[-1] = document(docs[-1]['path'], 'a' * 13000)
                with self.assertRaises(ValueError):
                    self.module.build_plan(documents=docs, claim=self.claim, query='Atlas',
                        as_of='2026-10-19', model='jev-1.13.0')

    def test_positive_only_plan_has_complete_coverage(self):
        self.docs = self.docs[:1]
        plan = self.plan()
        self.assertEqual(len(plan['tasks']), 1)
        self.assertTrue(self.module.summarize(plan, replies(plan))['usable'])

    def test_caller_edits_do_not_mutate_frozen_plan(self):
        plan = self.plan(); before = copy.deepcopy(plan)
        self.claim['text'] = 'Atlas retains thirty backups.'
        self.docs[0]['text'] = 'Policy changed.'
        self.assertEqual(plan, before)

    def test_altered_plan_cannot_reuse_old_receipts(self):
        plan = self.plan(); receipts = replies(plan)
        plan['tasks'][0]['state']['claims'][0]['text'] = 'A different claim.'
        result = self.module.summarize(plan, receipts)
        self.assertFalse(result['usable'])
        self.assertFalse(result['coverage']['complete'])
