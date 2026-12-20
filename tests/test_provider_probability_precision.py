"""Two-decimal wire rounding does not authorize normalization or weaker gates."""
import copy
import unittest
from second_brain_mcp.typesafe_client import validate_result, TypeSafeError
from second_brain_mcp.read_verification import _decision

class ProbabilityPrecisionTests(unittest.TestCase):
    def response(self, values, confidence=.94):
        keys=('supported','contradicted','insufficient','unclear')
        questions={'check':{'criteria':dict.fromkeys(keys,'fixture')}}
        result={'model':'jev-1.13.0','usage':{'input_tokens':1},'answers':{'check':{
            'type':'choice','choice':'supported','confidence':confidence,
            'probabilities':dict(zip(keys,values))}}}
        return result,questions

    def test_observed_two_decimal_mass_shortfall_passes_without_rewriting(self):
        result,questions=self.response([.93,0,.01,.05])
        original=copy.deepcopy(result)
        self.assertIs(validate_result(result,questions,'jev-1.13.0'),result)
        self.assertEqual(result,original)

    def test_two_decimal_rounding_excess_is_symmetric(self):
        result,questions=self.response([.94,.02,.02,.03])
        self.assertIs(validate_result(result,questions,'jev-1.13.0'),result)

    def test_high_precision_or_large_mass_errors_are_still_rejected(self):
        for values in ([.9301,0,.01,.05],[.93,0,.01,.03],[.96,.02,.02,.03],
                       [.95,.04,.02,.01],[.8,0,0,0]):
            with self.subTest(values=values), self.assertRaises(TypeSafeError) as error:
                result,questions=self.response(values)
                validate_result(result,questions,'jev-1.13.0')
            self.assertEqual(error.exception.detail,'probability_mass')

    def test_rounding_cannot_promote_confidence_or_probability_across_gate(self):
        for values,confidence in (([.94,.03,.01,.01],.99),([.95,.02,.01,.01],.94)):
            result,questions=self.response(values,confidence)
            validate_result(result,questions,'jev-1.13.0')
            answer=result['answers']['check']
            decision=_decision(answer,'supported')
            self.assertFalse(decision['usable'])
            self.assertEqual(decision['confidence'],confidence)
            self.assertEqual(decision['selected_probability'],values[0])

    def test_winner_and_range_validation_are_not_bypassed(self):
        result,questions=self.response([.93,0,.01,.05])
        result['answers']['check']['choice']='insufficient'
        with self.assertRaises(TypeSafeError) as error:
            validate_result(result,questions,'jev-1.13.0')
        self.assertEqual(error.exception.detail,'selected_choice')
        result['answers']['check']['probabilities']['unclear']=-.01
        with self.assertRaises(TypeSafeError) as error:
            validate_result(result,questions,'jev-1.13.0')
        self.assertEqual(error.exception.detail,'probability_range')
