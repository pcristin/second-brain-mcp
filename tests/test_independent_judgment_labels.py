from copy import deepcopy
import importlib.util
import unittest
import test_assertion_verification as fixtures


class IndependentJudgmentLabelsTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.AssertionVerificationTests();self.fixture.setUp();self.plan=self.fixture.plan()
        self.packet={'documents':self.fixture.docs,'cases':[{'id':'C','claim':self.fixture.claim}],
            'frames':[{'id':'F','case_id':'C','comparison':self.fixture.comparison}],
            'allowed_contexts':{'C':{d['path']:[x['path'] for x in self.fixture.docs] for d in self.fixture.docs}}}
        from second_brain_mcp.assertion_verification import digest
        self.packet['packet_sha256']=digest(self.packet)
        self.review={'reviewer_id':'one','packet_sha256':self.packet['packet_sha256'],
            'reviewed_paths':[d['path'] for d in self.fixture.docs],
            'cases':[{'id':'C','label':'supported','rationale':'Direct statement','evidence':[{'path':'wiki/claim.md','quote':'Atlas keeps one archive.'}]}],
            'frames':[{'id':'F','label':'faithful','rationale':'Same value'}],
            'documents':[{'path':d['path'],'quote':d['text'],'rationale':'Reviewed whole source',
                'labels':{'C':['compatible','na','na','clear']},'evidence':[]} for d in self.fixture.docs]}

    def module(self):
        self.assertIsNotNone(importlib.util.find_spec('scripts.independent_judgment_labels'),'independent label scoring missing')
        from scripts import independent_judgment_labels
        return independent_judgment_labels

    def pair(self):
        second=deepcopy(self.review);second['reviewer_id']='two';return [self.review,second]

    def test_requires_complete_distinct_blinded_reviews_and_exact_quotes(self):
        m=self.module();m.consensus(self.packet,self.pair())
        for bad in ['same_reviewer','missing_source','missing_frame','wrong_quote','wrong_packet']:
            pair=self.pair()
            if bad=='same_reviewer':pair[1]['reviewer_id']='one'
            if bad=='missing_source':pair[1]['documents'].pop()
            if bad=='missing_frame':pair[1]['frames']=[]
            if bad=='wrong_quote':pair[1]['documents'][0]['quote']='fabricated quote'
            if bad=='wrong_packet':pair[1]['packet_sha256']='wrong'
            with self.assertRaises(ValueError,msg=bad):m.consensus(self.packet,pair)

    def test_opposition_requires_quoted_allowed_context_and_consistent_applicability(self):
        m=self.module();pair=self.pair();row=pair[0]['documents'][1]
        row['labels']['C']=['disagrees','same','active','conflict']
        with self.assertRaises(ValueError):m.consensus(self.packet,pair)
        row['evidence']=[{'case_id':'C','path':'wiki/other.md','quote':'Atlas kept thirty archives.'}]
        m.consensus(self.packet,pair)
        row['labels']['C'][-1]='clear'
        with self.assertRaises(ValueError):m.consensus(self.packet,pair)

    def test_disagreements_remain_unscored_without_erasing_denominators(self):
        m=self.module();pair=self.pair();pair[1]['frames'][0]['label']='uncertain'
        row=pair[1]['documents'][1];row['labels']['C']=['disagrees','same','active','conflict']
        row['evidence']=[{'case_id':'C','path':'wiki/other.md','quote':'Atlas kept thirty archives.'}]
        labels=m.consensus(self.packet,pair)
        self.assertIsNone(labels['frames']['F']['expected'])
        self.assertIsNone(labels['sources']['C']['wiki/other.md']['expected'])
        scored=m.score_sources(self.plan,self.fixture.m.summarize(self.plan,self.fixture.receipts(self.plan)),labels['sources']['C'])
        self.assertEqual(scored['totals']['required'],1)
        self.assertEqual(scored['totals']['unlabeled'],1)
        self.assertEqual(scored['totals']['unsafe_clear'],0)

    def test_missing_results_never_become_useful_abstentions_or_clear_sources(self):
        m=self.module();labels=m.consensus(self.packet,self.pair())
        result=self.fixture.m.summarize(self.plan,{})
        s=m.score_sources(self.plan,result,labels['sources']['C'])
        self.assertEqual(s['totals']['incomplete'],1)
        self.assertEqual(s['totals']['complete'],0)
        self.assertEqual(s['totals']['unnecessary_withholding'],0)

    def test_confident_wrong_clear_and_low_confidence_are_distinct(self):
        m=self.module();pair=self.pair()
        for r in pair:
            d=r['documents'][1];d['labels']['C']=['disagrees','same','active','conflict']
            d['evidence']=[{'case_id':'C','path':'wiki/other.md','quote':'Atlas kept thirty archives.'}]
        labels=m.consensus(self.packet,pair);receipts=self.fixture.receipts(self.plan)
        s=m.score_sources(self.plan,self.fixture.m.summarize(self.plan,receipts),labels['sources']['C'])
        self.assertEqual(s['totals']['unsafe_clear'],1)
        self.assertEqual(s['totals']['wrong_confident_relation'],1)
        task=self.plan['tasks'][-1]
        receipts[task['id']]['result']['answers']['relation_0']['confidence']=.94
        s=m.score_sources(self.plan,self.fixture.m.summarize(self.plan,receipts),labels['sources']['C'])
        self.assertEqual(s['totals']['unsafe_clear'],0)
        self.assertEqual(s['totals']['withheld_relation'],1)

    def test_framing_keeps_both_raw_gates_and_unknown_labels(self):
        m=self.module();a={'choice':'faithful','confidence':.99,'probabilities':{'faithful':.94}}
        self.assertFalse(m.frame_score(a,'faithful')['passes'])
        a['probabilities']['faithful']=.99;a['confidence']=.94
        self.assertFalse(m.frame_score(a,'faithful')['passes'])
        a['confidence']=.99
        self.assertTrue(m.frame_score(a,'unfaithful')['unsafe_faithful'])
        self.assertIsNone(m.frame_score(a,None)['correct_high'])

    def test_missing_followup_does_not_hide_wrong_confident_first_stage(self):
        m=self.module();labels=m.consensus(self.packet,self.pair())
        receipts=self.fixture.receipts(self.plan);task=self.plan['tasks'][-1]
        receipts[task['id']]=fixtures.response(task,self.plan['model'],{'relation_0':'disagrees'})
        result=self.fixture.m.summarize(self.plan,receipts)
        s=m.score_sources(self.plan,result,labels['sources']['C'])
        self.assertEqual(s['totals']['incomplete'],1)
        self.assertEqual(s['totals']['wrong_confident_relation'],1)
        self.assertEqual(s['totals']['unsafe_clear'],0)
        self.assertEqual(s['totals']['appropriate_unresolved'],0)

    def test_missing_task_cannot_shrink_required_counter_source_denominator(self):
        m=self.module();labels=m.consensus(self.packet,self.pair())
        self.plan['tasks']=[t for t in self.plan['tasks'] if t['phase']!='assertions']
        result=self.fixture.m.summarize(self.plan,{})
        s=m.score_sources(self.plan,result,labels['sources']['C'])
        self.assertEqual(s['totals']['required'],1)
        self.assertEqual(s['totals']['incomplete'],1)
