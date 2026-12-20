import copy
import importlib.util
import unittest
from test_split_verification import document, replies
from second_brain_mcp.split_verification import summarize, build_plan as baseline_plan


class TemporalCounterevidenceTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.temporal_counterevidence'),
                             'temporal/scope candidate missing')
        from second_brain_mcp.temporal_counterevidence import build_plan
        self.build = build_plan
        self.docs = [document('wiki/current.md', 'Current owner policy: keep four prints.'),
                     document('wiki/old.md', 'Earlier policy: keep eight prints.'),
                     document('wiki/bridge.md', 'On 2026-10-15 the owner replaced eight prints with four prints.'),
                     document('wiki/neutral.md', 'A separate project has a blue logo.')]
        self.docs[0]['metadata'].update(supersedes=['wiki/bridge.md'], valid_from='2026-10-15', scope='archive')
        self.docs[2]['metadata'].update(supersedes=['wiki/old.md'], valid_from='2026-10-15', scope='archive')
        self.claim = {'text': 'Current owner policy: keep four prints.', 'citation_paths': ['wiki/current.md']}

    def arguments(self):
        return dict(documents=self.docs, claim=self.claim, query='Print retention policy',
                    as_of='2026-10-19T12:00:00Z', model='jev-1.13.0')

    def test_incoming_chain_is_present_with_target_and_cited_policy(self):
        plan = self.build(**self.arguments())
        task = next(t for t in plan['tasks'] if t['targets'] == ['wiki/old.md'])
        paths = [d['path'] for d in task['state']['sources']]
        self.assertCountEqual(paths, ['wiki/current.md', 'wiki/old.md', 'wiki/bridge.md'])
        self.assertNotIn('wiki/neutral.md', paths)
        frames = task['state']['declared_relations']
        self.assertEqual(next(f for f in frames if f['path'] == 'wiki/bridge.md')['valid_from'], '2026-10-15')
        self.assertEqual(task['questions'].keys(), {'counter_0'})

    def test_support_request_is_identical_to_baseline_and_all_targets_checked_once(self):
        plan = self.build(**self.arguments()); baseline = baseline_plan(**self.arguments())
        self.assertEqual(plan['tasks'][0], baseline['tasks'][0])
        self.assertCountEqual([p for t in plan['tasks'][1:] for p in t['targets']],
                              [d['path'] for d in self.docs[1:]])
        self.assertTrue(summarize(plan, replies(plan))['usable'])

    def test_source_order_does_not_change_counter_requests(self):
        first = self.build(**self.arguments()); self.docs.reverse()
        second = self.build(**self.arguments())
        self.assertEqual([t['id'] for t in first['tasks']], [t['id'] for t in second['tasks']])

    def test_missing_chain_blocks_target_without_pruning_other_sources(self):
        self.docs[1]['metadata']['superseded_by'] = ['wiki/missing.md']
        plan = self.build(**self.arguments())
        task = next(t for t in plan['tasks'] if t['targets'] == ['wiki/old.md'])
        self.assertIn('missing_relation_source', task['blocked'])
        result = summarize(plan, replies(plan))
        self.assertFalse(result['usable'])
        self.assertFalse(result['coverage']['complete'])
        self.assertEqual(set(plan['hashes']), {d['path'] for d in self.docs})

    def test_large_chain_is_explicitly_blocked_not_truncated(self):
        for i in range(9):
            d = document(f'wiki/chain-{i}.md', 'Historical record.')
            d['metadata']['supersedes'] = ['wiki/old.md' if i == 0 else f'wiki/chain-{i-1}.md']
            self.docs.append(d)
        plan = self.build(**self.arguments())
        self.assertTrue(any('relation_context_too_large' in t.get('blocked', []) for t in plan['tasks']))
        self.assertFalse(summarize(plan, replies(plan))['usable'])

    def test_low_scores_conflicts_and_unresolved_relationships_remain_withheld(self):
        plan = self.build(**self.arguments())
        for choice, score, probability in [('clear', .94, 1), ('clear', .99, .94),
                                           ('conflict', .99, 1), ('unresolved', .99, 1)]:
            receipts = replies(plan)
            a = receipts[plan['tasks'][-1]['id']]['result']['answers']['counter_0']
            a.update(choice=choice, confidence=score, probabilities={c: probability if c == choice else (1-probability)/2 for c in a['probabilities']})
            self.assertFalse(summarize(plan, receipts)['usable'])

    def test_metadata_edits_are_bound_but_not_treated_as_automatic_truth(self):
        original = self.build(**self.arguments())
        self.docs[2]['metadata']['scope'] = 'another-project'
        changed = self.build(**self.arguments())
        self.assertNotEqual(original['tasks'][1]['id'], changed['tasks'][1]['id'])
        self.assertFalse(summarize(changed, replies(original))['usable'])
        self.assertEqual(self.claim['text'], changed['claim']['text'])

    def test_plan_mutation_and_excluded_linked_evidence_fail_closed(self):
        plan = self.build(**self.arguments()); receipts = replies(plan)
        plan['tasks'][-1]['state']['declared_relations'][0]['valid_from'] = '2099-01-01'
        self.assertFalse(summarize(plan, receipts)['usable'])
        self.docs[2]['metadata']['privacy'] = 'sensitive'
        with self.assertRaises(ValueError): self.build(**self.arguments())

    def test_large_target_does_not_abort_small_target_assessment(self):
        self.docs = [document(f'wiki/p{i}.md', 'Positive policy. ' * 550) for i in range(4)]
        self.claim['citation_paths'] = [d['path'] for d in self.docs]
        self.docs.extend([document('wiki/small.md', 'Unrelated short note.'),
                          document('wiki/large.md', 'x' * 12000)])
        plan = self.build(**self.arguments())
        large = next(t for t in plan['tasks'] if t['targets'] == ['wiki/large.md'])
        small = next(t for t in plan['tasks'] if t['targets'] == ['wiki/small.md'])
        self.assertIn('relation_context_too_large', large['blocked'])
        self.assertFalse(small['blocked'])
        result = summarize(plan, replies(plan))
        self.assertFalse(result['usable'])
        self.assertTrue(any(c.get('path') == 'wiki/small.md' for c in result['checks']))

    def test_eight_citations_preserve_support_and_locally_block_extra_source(self):
        self.docs = [document(f'wiki/p{i}.md', 'Policy statement.') for i in range(8)]
        self.claim['citation_paths'] = [d['path'] for d in self.docs]
        self.docs.append(document('wiki/extra.md', 'Other statement.'))
        plan = self.build(**self.arguments())
        self.assertEqual(plan['tasks'][0]['phase'], 'support')
        self.assertIn('relation_context_too_large', plan['tasks'][1]['blocked'])
