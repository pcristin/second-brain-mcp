import copy
import importlib
import unittest
from test_split_verification import document, replies
from second_brain_mcp.temporal_counterevidence import build_plan


class CounterevidenceAuditTests(unittest.TestCase):
    def setUp(self):
        self.module=importlib.import_module('scripts.audit_counterevidence')
        self.plan=build_plan(documents=[document('wiki/current.md','Keep one archive.'),
            document('wiki/old.md','Keep thirty archives.')],
            claim={'text':'Keep one archive.','citation_paths':['wiki/current.md']},
            query='Retention?',as_of='2026-10-19T12:00:00Z',model='jev-1.13.0')
        self.receipts=replies(self.plan)
        self.manifest={'cases':[{'id':'case','expected':True,'plans':{'temporal_v2':self.plan}}]}

    def audit(self):
        return self.module.audit(self.manifest,self.receipts)

    def test_low_confidence_clear_is_not_reported_as_contradiction(self):
        t=self.plan['tasks'][1]
        a=self.receipts[t['id']]['result']['answers']['counter_0']
        a.update(choice='clear',confidence=.94,probabilities={'clear':.96,'conflict':.02,'unresolved':.02})
        row=self.audit()['cases'][0]
        self.assertFalse(row['usable']);self.assertTrue(row['coverage']['complete'])
        b=row['counterevidence_blockers'][0]
        self.assertEqual(b['kind'],'uncertain_clear')
        self.assertEqual(b['failed_gates'],['confidence'])
        self.assertAlmostEqual(b['confidence_from_displayed_probability'],.94)
        self.assertAlmostEqual(b['implied_probability_at_confidence_floor'],.9666666666666667)
        self.assertEqual(b['request_source_paths'],['wiki/current.md','wiki/old.md'])

    def test_conflict_unresolved_and_missing_receipt_are_distinct(self):
        t=self.plan['tasks'][1];a=self.receipts[t['id']]['result']['answers']['counter_0']
        for choice in ['conflict','unresolved']:
            a.update(choice=choice,confidence=1,probabilities={k:1 if k==choice else 0 for k in a['probabilities']})
            self.assertEqual(self.audit()['cases'][0]['counterevidence_blockers'][0]['kind'],choice)
        del self.receipts[t['id']]
        row=self.audit()['cases'][0]
        self.assertFalse(row['coverage']['complete'])
        self.assertEqual(row['operational_blockers'][0]['reason'],'missing_or_invalid_result')

    def test_audit_does_not_change_raw_scores_or_inputs(self):
        before=copy.deepcopy((self.manifest,self.receipts));self.audit()
        self.assertEqual(before,(self.manifest,self.receipts))

    def test_invalid_plan_and_receipts_cannot_become_semantic_abstention(self):
        self.plan['tasks'][1]['state']['sources'][0]['text']='changed'
        row=self.audit()['cases'][0]
        self.assertFalse(row['usable']);self.assertFalse(row['coverage']['complete'])
        self.assertEqual(row['operational_blockers'][0]['reason'],'plan_changed')

    def test_missing_link_reports_operational_context_gap(self):
        docs=[document('wiki/a.md','Keep one.'),document('wiki/b.md','Old policy.')]
        docs[1]['metadata']['superseded_by']=['wiki/missing.md']
        plan=build_plan(documents=docs,claim={'text':'Keep one.','citation_paths':['wiki/a.md']},
                        query='Policy?',as_of='2026-10-19T12:00:00Z',model='jev-1.13.0')
        result=self.module.audit({'cases':[{'id':'x','plans':{'v2':plan}}]},replies(plan))
        row=result['cases'][0]
        self.assertFalse(row['coverage']['complete'])
        self.assertEqual(row['operational_blockers'][0]['reason'],'context_unavailable')

    def test_both_score_gates_and_question_specific_floor_are_reported(self):
        t=self.plan['tasks'][1];a=self.receipts[t['id']]['result']['answers']['counter_0']
        a.update(choice='clear',confidence=.86,probabilities={'clear':.91,'conflict':.05,'unresolved':.04})
        b=self.audit()['cases'][0]['counterevidence_blockers'][0]
        self.assertEqual(b['failed_gates'],['confidence','selected_probability'])
        self.assertEqual(b['confidence'],.86)
