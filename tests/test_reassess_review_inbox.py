import unittest
from unittest.mock import patch
from scripts import reassess_review_inbox as script


class ReassessmentRetryTests(unittest.TestCase):
    def test_invalid_response_retries_then_returns_valid_judgment(self):
        failed={'status':'provider_unavailable','reason':'invalid_response'}
        with patch.object(script,'assess_inbox_review',side_effect=[failed,failed,{'status':'retained'}]) as assess,patch.object(script.time,'sleep') as sleep:
            result=script.assess_with_retries(None,None,None,'review',apply=True)
        self.assertEqual(result['status'],'retained')
        self.assertEqual(assess.call_count,3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list],[30,60])

    def test_provider_failure_is_bounded(self):
        failed={'status':'provider_unavailable','reason':'invalid_response'}
        with patch.object(script,'assess_inbox_review',return_value=failed) as assess,patch.object(script.time,'sleep'):
            self.assertEqual(script.assess_with_retries(None,None,None,'review',apply=True),failed)
        self.assertEqual(assess.call_count,3)

    def test_authentication_failure_does_not_retry(self):
        failed={'status':'provider_unavailable','reason':'auth'}
        with patch.object(script,'assess_inbox_review',return_value=failed) as assess,patch.object(script.time,'sleep') as sleep:
            self.assertEqual(script.assess_with_retries(None,None,None,'review',apply=True),failed)
        self.assertEqual(assess.call_count,1)
        sleep.assert_not_called()
