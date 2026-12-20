import importlib.util
import tempfile
import unittest
from pathlib import Path
from test_assertion_verification import response
from test_split_verification import document
from second_brain_mcp.assertion_verification import digest


class AssertionEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('scripts.eval_assertion_verification'),'assertion evaluator missing')
        from scripts import eval_assertion_verification as module
        self.m=module
        self.packet={'as_of':'2026-10-19T12:00:00Z','documents':[
            document('wiki/a.md','A keeps one archive.'),document('wiki/b.md','B keeps three.')],
            'cases':[{'id':'A01','query':'A policy','claim':{'text':'A keeps one archive.','citation_paths':['wiki/a.md']}}]}
        self.packet['packet_sha256']=digest(self.packet)
        self.frames={'A01':{'attribute':'retained archive count','value':'one'}}
        self.labels=[{'reviewer_id':name,'packet_sha256':self.packet['packet_sha256'],
            'reviewed_paths':['wiki/a.md','wiki/b.md'],'cases':[{'id':'A01','label':'supported',
             'rationale':'The cited source explicitly states the count.','unresolved':[],
             'evidence_paths':['wiki/a.md'],'evidence':[{'path':'wiki/a.md','quote':'A keeps one archive.'}]}]} for name in ['a','b']]

    def test_changed_candidate_frames_packet_and_incomplete_labels_are_rejected(self):
        pre=self.m.prelabel(self.packet,self.frames)
        frozen=self.m.freeze(self.packet,self.frames,pre,self.labels)
        self.assertEqual(frozen['label_summary']['agreed'],1)
        self.assertEqual(set(frozen['cases'][0]['plans']),{'scope_time_v3','assertion_v4'})
        self.frames['A01']['value']='thirty'
        with self.assertRaises(ValueError):self.m.freeze(self.packet,self.frames,pre,self.labels)
        self.frames['A01']['value']='one';self.labels[1]['reviewed_paths'].pop()
        with self.assertRaises(ValueError):self.m.freeze(self.packet,self.frames,pre,self.labels)

    def test_fabricated_label_quote_rejected_and_disagreement_retained(self):
        pre=self.m.prelabel(self.packet,self.frames)
        self.labels[1]['cases'][0]['evidence'][0]['quote']='Invented'
        with self.assertRaises(ValueError):self.m.freeze(self.packet,self.frames,pre,self.labels)
        self.labels[1]['cases'][0]['evidence'][0]['quote']='one archive'
        self.labels[1]['cases'][0]['label']='insufficient'
        f=self.m.freeze(self.packet,self.frames,pre,self.labels)
        self.assertIsNone(f['cases'][0]['expected']);self.assertEqual(f['label_summary']['disagreements'],['A01'])

    def test_full_execution_followup_failure_and_resume_no_retry(self):
        frozen=self.m.freeze(self.packet,self.frames,self.m.prelabel(self.packet,self.frames),self.labels)
        calls=[]
        def attempt(plan,task):
            calls.append(task['id'])
            if task['phase']=='assertion_applicability':return {'request_sha256':task['id'],'failure':'provider_invalid_response'}
            if task['phase']=='assertions':return response(task,plan['model'],{'relation_0':'disagrees'})
            if task['phase']=='counterevidence':return response(task,plan['model'],{'relation':'compatible','scope':'uncertain','temporal':'uncertain'})
            return response(task,plan['model'])
        with tempfile.TemporaryDirectory() as directory:
            first=self.m.evaluate(frozen,Path(directory),attempt);count=len(calls)
            second=self.m.evaluate(frozen,Path(directory),attempt)
        self.assertEqual(len(calls),count);self.assertEqual(first,second)
        candidate=next(r for r in first['rows'] if r['arm']=='assertion_v4')
        self.assertFalse(candidate['result']['coverage']['complete']);self.assertFalse(candidate['result']['usable'])
        self.assertEqual(candidate['result']['coverage']['required_sources'],2)
        self.assertFalse(first['production_eligible'])

    def test_nonempty_invalid_response_does_not_count_as_valid(self):
        frozen=self.m.freeze(self.packet,self.frames,self.m.prelabel(self.packet,self.frames),self.labels)
        def invalid(plan,task):
            return {'request_sha256':task['id'],'result':{'model':plan['model'],'answers':{},'usage':{'input_tokens':100}}}
        for missing_usage in [False,True]:
            def attempt(plan,task):
                receipt=invalid(plan,task)
                if missing_usage:receipt['result'].pop('usage')
                return receipt
            with tempfile.TemporaryDirectory() as directory:report=self.m.evaluate(frozen,Path(directory),attempt)
            self.assertEqual(report['totals']['valid_responses'],0)
            self.assertTrue(all(not r['result']['coverage']['complete'] for r in report['rows']))
