import unittest
from unittest.mock import patch

from scripts.eval_daily_workflows import evaluate, summarize
from second_brain_mcp.retrieval import search_terms


class DailyWorkflowTests(unittest.TestCase):
    def test_russian_query_retains_search_terms(self):
        self.assertEqual(search_terms('Орбита: кому отправлять отчёт?'),
                         ['орбита', 'кому', 'отправлять', 'отчёт'])
        self.assertEqual(search_terms('How does retrieval retrieval_v2 work?'),
                         ['retrieval', 'retrieval_v2', 'work'])

    def test_disposable_transcript_pdf_and_correction_journeys(self):
        with patch('urllib.request.urlopen', side_effect=AssertionError('no network')):
            result = evaluate()
        self.assertTrue(result['passed'], result['cases'])
        self.assertEqual(result['abstention']['unnecessary_abstentions'], 0)
        self.assertEqual(result['abstention']['useful_abstentions'], 2)
        self.assertEqual(result['owner_review_burden']['repeat_read_review_delta'], 0)
        self.assertIsNone(result['owner_review_burden']['owner_minutes'])
        self.assertEqual(result['owner_review_burden']['source_ingest_reviews'], 3)

    def test_abstention_score_never_rewards_refusing_every_query(self):
        cases = [dict(passed=False, abstained=True, expected_abstention=False),
                 dict(passed=True, abstained=True, expected_abstention=True),
                 dict(passed=False, abstained=False, expected_abstention=True)]
        result = summarize(cases, {})
        self.assertFalse(result['passed'])
        self.assertEqual(result['abstention']['unnecessary_abstentions'], 1)
        self.assertEqual(result['abstention']['useful_abstentions'], 1)
        self.assertEqual(result['abstention']['unsupported_answers'], 1)
