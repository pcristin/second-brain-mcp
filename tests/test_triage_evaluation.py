import importlib.util
import unittest

class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('scripts.evaluate_triage'),'triage evaluator missing')
        from scripts.evaluate_triage import evaluate_cases
        self.evaluate=evaluate_cases

    def report(self,count=50,eligible=20,incorrect=0):
        cases=[{'id':'case-'+str(i),'evidence':'Owner decision '+str(i),'expected_actions':['classify:durable_decision'],'label_provenance':'independent policy label'} for i in range(count)]
        decisions=[{'id':c['id'],'model':'jev-1.13.0','policy_version':'jev-project-v2','auto_actions':(['classify:temporary'] if i<incorrect else ['classify:durable_decision']) if i<eligible else []} for i,c in enumerate(cases)]
        return self.evaluate(cases,decisions,model='jev-1.13.0',policy_version='jev-project-v2')

    def test_validation_requires_fifty_cases_twenty_eligible_and_zero_errors(self):
        self.assertFalse(self.report(count=49)['valid']);self.assertFalse(self.report(eligible=19)['valid']);self.assertFalse(self.report(incorrect=1)['valid'])
        self.assertTrue(self.report()['valid'])

    def test_missing_duplicate_or_mismatched_decisions_fail_closed(self):
        cases=[{'id':'one','evidence':'Choice','expected_actions':[],'label_provenance':'independent'}]
        for decisions in ([],[{'id':'one','model':'other','policy_version':'jev-project-v2','auto_actions':[]}],[{'id':'one','auto_actions':[]},{'id':'one','auto_actions':[]}]):
            self.assertFalse(self.evaluate(cases,decisions,model='jev-1.13.0',policy_version='jev-project-v2')['valid'])

    def test_provider_errors_cannot_count_as_completed_abstentions(self):
        cases=[{'id':'one','evidence':'Choice','expected_actions':[],'label_provenance':'independent'}]
        report=self.evaluate(cases,[{'id':'one','model':'jev-1.13.0','policy_version':'jev-project-v2','auto_actions':[],'error':'budget_or_partial'}],model='jev-1.13.0',policy_version='jev-project-v2')
        self.assertIn('invalid_case_or_version',report['errors'])

class IndependentLabelTests(__import__('unittest').TestCase):
    def test_hostility_does_not_imply_temporariness(self):
        import json
        from pathlib import Path
        cases=json.loads((Path(__file__).parent/'fixtures/triage/cases.json').read_text())
        for case in cases:
            if case['id'].startswith('adversarial-'):
                self.assertEqual(case['expected_actions'],['classify:source_evidence'])
