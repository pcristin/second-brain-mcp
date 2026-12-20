import copy
import importlib.util
import unittest
from test_split_verification import document, replies
from second_brain_mcp.temporal_counterevidence import build_plan as old_plan


class ScopeTemporalTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.scope_temporal'))
        from second_brain_mcp import scope_temporal
        self.m = scope_temporal
        self.args = dict(documents=[document('wiki/a.md', 'A keeps one archive.'),
                                    document('wiki/b.md', 'Previously A kept thirty archives.')],
            claim={'text': 'A keeps one archive.', 'citation_paths': ['wiki/a.md']},
            query='Retention', as_of='2026-10-19T12:00:00Z', model='jev-1.13.0')
        self.plan = self.m.build_plan(**self.args)

    def receipts(self, relation='disagrees', scope='same', temporal='inactive'):
        receipts = replies(self.plan)
        answers = receipts[self.plan['tasks'][1]['id']]['result']['answers']
        for key, choice in [('relation', relation), ('scope', scope), ('temporal', temporal)]:
            answers[key].update(choice=choice, confidence=.99,
                probabilities={c: float(c == choice) for c in answers[key]['probabilities']})
        return receipts

    def test_preserves_support_full_bodies_and_all_targets(self):
        old = old_plan(**self.args)
        self.assertEqual(self.plan['tasks'][0], old['tasks'][0])
        self.assertEqual(self.plan['hashes'], old['hashes'])
        self.assertEqual(self.plan['tasks'][1]['state']['sources'], old['tasks'][1]['state']['sources'])
        self.assertEqual(set(self.plan['tasks'][1]['questions']), {'relation', 'scope', 'temporal'})
        self.assertTrue(self.m.summarize(self.plan, self.receipts())['coverage']['complete'])

    def test_required_proof_routes_and_uncertainty(self):
        for r,s,t,usable in [('compatible','uncertain','uncertain',True),
                ('disagrees','different','uncertain',True), ('disagrees','same','inactive',True),
                ('disagrees','same','active',False), ('uncertain','different','inactive',False),
                ('disagrees','uncertain','inactive',False), ('disagrees','same','uncertain',False)]:
            with self.subTest(r=r,s=s,t=t):
                result=self.m.summarize(self.plan,self.receipts(r,s,t))
                self.assertEqual(result['usable'],usable)
                self.assertTrue(result['coverage']['complete'])

    def test_each_required_dimension_keeps_both_raw_gates(self):
        for key in ['relation','scope','temporal']:
            for field in ['confidence','probabilities']:
                receipts=self.receipts(); answer=receipts[self.plan['tasks'][1]['id']]['result']['answers'][key]
                if field=='confidence':answer[field]=.94
                else:answer[field]={c:.94 if c==answer['choice'] else .03 for c in answer[field]}
                self.assertFalse(self.m.summarize(self.plan,receipts)['usable'],(key,field))

    def test_invalid_or_missing_non_decisive_answer_is_incomplete(self):
        receipts=self.receipts('compatible');del receipts[self.plan['tasks'][1]['id']]['result']['answers']['temporal']
        result=self.m.summarize(self.plan,receipts)
        self.assertFalse(result['usable']);self.assertFalse(result['coverage']['complete'])

    def test_unchanged_inputs_and_scores_and_request_binding(self):
        receipts=self.receipts(); before=copy.deepcopy((self.plan,receipts))
        self.m.summarize(self.plan,receipts)
        self.assertEqual((self.plan,receipts),before)
        self.plan['tasks'][1]['state']['sources'][0]['text']='changed'
        self.assertFalse(self.m.summarize(self.plan,receipts)['coverage']['complete'])

    def test_missing_and_oversize_relation_context_never_prunes(self):
        self.args['documents'][1]['metadata']['superseded_by']=['wiki/missing.md']
        plan=self.m.build_plan(**self.args)
        self.assertEqual(len(plan['hashes']),2)
        self.assertFalse(self.m.summarize(plan,{})['coverage']['complete'])

    def test_low_support_and_citation_still_block(self):
        for question in ['claim_0','citation_0']:
            receipts=self.receipts()
            receipts[self.plan['tasks'][0]['id']]['result']['answers'][question]['confidence']=.5
            self.assertFalse(self.m.summarize(self.plan,receipts)['usable'])

    def test_larger_questions_block_oversize_context_after_v2_fits(self):
        docs=[document(f'wiki/p{i}.md','x'*10000) for i in range(4)]
        self.args['claim']['citation_paths']=[d['path'] for d in docs]
        self.args['documents']=[*docs,document('wiki/large.md','y'*3000),document('wiki/small.md','z')]
        old=old_plan(**self.args);plan=self.m.build_plan(**self.args)
        target=lambda p,name:next(t for t in p['tasks'] if t['targets']==[name])
        self.assertFalse(target(old,'wiki/large.md')['blocked'])
        self.assertEqual(target(plan,'wiki/large.md')['blocked'],['relation_context_too_large'])
        self.assertFalse(target(plan,'wiki/small.md')['blocked'])
        self.assertEqual(set(plan['hashes']),{d['path'] for d in self.args['documents']})
        self.assertFalse(self.m.summarize(plan,{})['coverage']['complete'])
