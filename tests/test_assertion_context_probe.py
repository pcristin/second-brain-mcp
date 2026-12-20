import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from second_brain_mcp import assertion_verification as candidate
from test_assertion_verification import response
from test_split_verification import document


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.docs=[document('wiki/c.md','Atlas keeps one archive.'),
                   document('wiki/o.md','# Another record\n\nRelated: [[Wiki Index]]\n\nBoreal keeps fifty.\n')]
        plan=candidate.build_plan(documents=self.docs, claim={'text':'Atlas keeps one archive.',
            'citation_paths':['wiki/c.md']}, comparison={'attribute':'retention count','value':'one'},
            query='Retention', as_of='2026-10-19T12:00:00Z', model='jev-1.13.0')
        self.origin={'cases':[{'id':'A03','plans':{'assertion_v4':plan}}]}
        self.origin['fingerprint']=candidate.digest(self.origin)
        self.controls={'A03':{'attribute':'retention count','value':'fifty'}}

    def module(self):
        import importlib.util
        self.assertIsNotNone(importlib.util.find_spec('scripts.probe_assertion_context'), 'probe runner missing')
        from scripts import probe_assertion_context
        return probe_assertion_context

    def test_probe_changes_one_variable_and_retains_every_context_byte(self):
        m=self.module(); frozen=m.freeze(self.origin,self.controls,count=1)
        rows=frozen['requests']
        self.assertEqual(len(rows),6)  # Four frame tasks and two whole-path grouping arms.
        frames=[r for r in rows if r['experiment']=='framing']
        self.assertEqual({r['expected'] for r in frames},{'faithful','unfaithful'})
        for t in rows:
            self.assertEqual(t['state']['sources'],self.docs[:1] if t['phase']=='framing' else self.docs)
        grouped=next(r for r in rows if r['arm']=='grouped')
        self.assertEqual(''.join(s['text'] for s in grouped['state']['assertion_spans']),self.docs[1]['text'])
        for expected in ['faithful','unfaithful']:
            pair=[r for r in frames if r['expected']==expected]
            self.assertEqual(pair[0]['state'],pair[1]['state'])
        changed=deepcopy(self.origin);changed['cases'][0]['id']='different'
        with self.assertRaises(ValueError):m.freeze(changed,self.controls,count=1)

    def test_invalid_results_remain_missing_and_resume_never_retries(self):
        m=self.module();frozen=m.freeze(self.origin,self.controls,count=1)
        called=[]
        def attempt(t):
            called.append(t['id']);r=response(t,t['model'])
            del r['result']['answers'][next(iter(t['questions']))]
            return r
        with tempfile.TemporaryDirectory() as temp:
            out=Path(temp)
            result=m.run(frozen,out,attempt)
            self.assertEqual(result['totals']['missing_or_invalid'],6)
            self.assertEqual(result['totals']['reported_input_tokens_valid_responses'],0)
            m.run(frozen,out,lambda t:self.fail('retried invalid result'))
            self.assertEqual(len(called),6)
            altered=deepcopy(frozen);altered['requests'].pop()
            with self.assertRaises(ValueError):m.run(altered,out,attempt)
