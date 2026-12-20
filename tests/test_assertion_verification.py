import importlib.util
import unittest
from unittest.mock import patch
from test_split_verification import document, replies


def response(task, model, choices=None):
    receipt=replies({'tasks':[task],'model':model})[task['id']]
    for key,answer in receipt['result']['answers'].items():
        choice=(choices or {}).get(key, 'faithful' if key=='frame' else
                'supported' if key.startswith('claim') else 'relevant' if key.startswith(('citation','source')) else
                'compatible' if key.startswith('relation') else 'different' if key.startswith('scope') else 'uncertain')
        answer.update(choice=choice, confidence=.99,
                      probabilities={c:float(c==choice) for c in task['questions'][key]['criteria']})
    return receipt


class AssertionVerificationTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.assertion_verification'), 'explicit assertion verifier missing')
        from second_brain_mcp import assertion_verification as module
        self.m=module
        self.docs=[document('wiki/claim.md','Atlas keeps one archive.'),
                   document('wiki/other.md','Atlas kept thirty archives.\n\nBoreal keeps fifty archives.\n')]
        self.claim={'text':'Atlas keeps one archive.','citation_paths':['wiki/claim.md']}
        self.comparison={'attribute':'retention policy archive count','value':'one'}

    def plan(self):
        return self.m.build_plan(documents=self.docs,claim=self.claim,comparison=self.comparison,query='Atlas retention',
                                 as_of='2026-10-19T12:00:00Z',model='jev-1.13.0')

    def receipts(self,plan):
        return {t['id']:response(t,plan['model']) for t in plan['tasks'] if not t.get('blocked')}

    def test_spans_cover_every_character_and_no_source_body_is_removed(self):
        plan=self.plan();targets=[t for t in plan['tasks'] if t['phase']=='assertions']
        spans=[s for t in targets for s in t['state']['assertion_spans']]
        self.assertEqual(''.join(s['text'] for s in spans),self.docs[1]['text'])
        self.assertEqual([(s['start'],s['end']) for s in spans],[(0,29),(29,58)])
        self.assertTrue(all(t['state']['sources']==self.docs for t in targets))
        self.assertTrue(self.m.summarize(plan,self.receipts(plan))['usable'])

    def test_bad_frame_and_either_raw_gate_withhold_without_reducing_coverage(self):
        plan=self.plan()
        for field in ['frame','confidence','probability']:
            receipts=self.receipts(plan)
            t=next(t for t in plan['tasks'] if t['phase']==('framing' if field=='frame' else 'assertions'))
            key=next(iter(t['questions']));answer=receipts[t['id']]['result']['answers'][key]
            if field=='frame':answer.update(choice='unfaithful',probabilities={'faithful':0.,'unfaithful':1.,'uncertain':0.})
            elif field=='confidence':answer['confidence']=.94
            else:answer['probabilities']={'compatible':.94,'disagrees':.03,'uncertain':.03}
            result=self.m.summarize(plan,receipts)
            self.assertFalse(result['usable']);self.assertTrue(result['coverage']['complete'])

    def test_opposition_requires_bound_followup_and_every_assertion_clear(self):
        plan=self.plan();receipts=self.receipts(plan)
        t=next(t for t in plan['tasks'] if t['phase']=='assertions')
        receipts[t['id']]=response(t,plan['model'],{'relation_0':'disagrees','relation_1':'disagrees'})
        followups=self.m.followups(plan,receipts)
        self.assertEqual(len(followups),1)
        result=self.m.summarize(plan,receipts)
        self.assertFalse(result['coverage']['complete'])
        f=followups[0];receipts[f['id']]=response(f,plan['model'],{'scope_0':'different','scope_1':'same','temporal_1':'active'})
        result=self.m.summarize(plan,receipts)
        self.assertTrue(result['coverage']['complete']);self.assertFalse(result['usable'])
        self.assertIn('conflict',[c['judgment'] for c in result['checks'] if c['phase']=='assertion'])
        receipts[f['id']]=response(f,plan['model'],{'scope_0':'different','scope_1':'same','temporal_1':'inactive'})
        self.assertTrue(self.m.summarize(plan,receipts)['usable'])
        receipts[t['id']]['result']['answers']['relation_0']['confidence']=.98
        self.assertFalse(self.m.summarize(plan,receipts)['coverage']['complete'])

    def test_missing_or_partial_response_never_becomes_complete(self):
        plan=self.plan();receipts=self.receipts(plan)
        t=next(t for t in plan['tasks'] if t['phase']=='assertions')
        del receipts[t['id']]['result']['answers']['relation_1']
        result=self.m.summarize(plan,receipts)
        self.assertFalse(result['coverage']['complete']);self.assertEqual(result['coverage']['required_sources'],2)

    def test_many_spans_are_batched_not_truncated_and_plan_tampering_blocks(self):
        self.docs[1]['text']='\n\n'.join('Sentence '+str(i) for i in range(41))
        plan=self.plan();tasks=[t for t in plan['tasks'] if t['phase']=='assertions']
        self.assertGreater(len(tasks),1);self.assertEqual(sum(len(t['questions']) for t in tasks),41)
        self.assertTrue(all(len(t['questions'])<=10 for t in tasks))
        receipts=self.receipts(plan);self.assertTrue(self.m.summarize(plan,receipts)['usable'])
        plan['tasks'].pop()
        self.assertFalse(self.m.summarize(plan,receipts)['coverage']['complete'])

    def test_missing_history_and_oversized_context_remain_required(self):
        self.docs[1]['metadata']['superseded_by']='wiki/missing.md'
        plan=self.plan();result=self.m.summarize(plan,self.receipts(plan))
        self.assertFalse(result['coverage']['complete']);self.assertEqual(result['coverage']['required_sources'],2)
        self.docs[1]['metadata'].clear()
        with patch.object(self.m,'MAX_REQUEST_BYTES',100):plan=self.plan()
        result=self.m.summarize(plan,self.receipts(plan))
        self.assertFalse(result['coverage']['complete']);self.assertEqual(result['coverage']['required_sources'],2)

    def test_missing_or_sensitive_comparison_rejected(self):
        self.comparison=None
        with self.assertRaises(ValueError):self.plan()
        self.comparison={'attribute':'password=supersecret123','value':'one'}
        with self.assertRaises(ValueError):self.plan()
