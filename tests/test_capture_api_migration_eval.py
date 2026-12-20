"""Strict capture API oracle tests; never execute the blind migration corpus."""
import unittest
from scripts import eval_attributed_capture as engine


class StrictCaptureOracleTests(unittest.TestCase):
    def rejected_observation(self):
        return {'captures':[{'is_error':False,'arguments':{'content':'fixture'},
                            'source_preservation_attempts':0,
                            'result':{'outcome':'rejected_validation','field':'purpose'}}],
                'before':{'files':{},'registry':[]},'after':{'files':{},'registry':[]},'calls':[]}

    def test_python_structured_rejection_is_required(self):
        obs=self.rejected_observation()
        checks=engine.check_invariants({'expected':['python_purpose_rejects']},obs)
        self.assertTrue(checks['python_purpose_rejects']['passed'])
        obs['captures'][0]['result']={'outcome':'recorded_unverified'}
        self.assertFalse(engine.check_invariants({'expected':['python_purpose_rejects']},obs)['python_purpose_rejects']['passed'])

    def test_rejection_after_source_attempt_fails_contract(self):
        obs=self.rejected_observation();obs['captures'][0]['source_preservation_attempts']=1
        self.assertFalse(engine.check_invariants({'expected':['python_purpose_rejects']},obs)['python_purpose_rejects']['passed'])

    def test_legacy_draft_phase_has_no_allowance(self):
        obs={'calls':[],'phase':'legacy_capture'}
        with self.assertRaisesRegex(RuntimeError,'offline provider trap'):
            engine.OfflineProvider(obs,{}).draft_memory('fixture')

    def test_new_registry_mutation_fails_rejected_call(self):
        obs=self.rejected_observation();obs['after']['registry']=[{'path':'unexpected'}]
        self.assertFalse(engine.check_invariants({'expected':['no_persistent_side_effects']},obs)['no_persistent_side_effects']['passed'])
