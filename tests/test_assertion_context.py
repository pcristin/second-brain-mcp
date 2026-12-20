"""Lossless grouping must never hide assertions in headings or link labels."""
import unittest
from second_brain_mcp import assertion_verification as candidate
import test_assertion_verification as fixtures
from test_assertion_verification import response


class ContextGroupingTests(unittest.TestCase):
    def test_headings_and_navigation_travel_with_body_without_losing_characters(self):
        self.assertTrue(hasattr(candidate, 'context_spans'), 'contextual grouping missing')
        text = '# Not deployed\n\nRelated: [[Wiki Index]]\n\nA proposed change.\n\nSecond paragraph.\n\n## Still pending\n\nAnother proposal.\n\nRelated: [[Deployment failed]]\n'
        units = candidate.context_spans(text)
        self.assertEqual([u['text'] for u in units], [
            '# Not deployed\n\nRelated: [[Wiki Index]]\n\nA proposed change.\n\n',
            'Second paragraph.\n\n',
            '## Still pending\n\nAnother proposal.\n\nRelated: [[Deployment failed]]\n'])
        self.assertEqual(''.join(u['text'] for u in units), text)
        for i, u in enumerate(units):
            self.assertEqual(u['id'], i)
            self.assertEqual(text[u['start']:u['end']], u['text'])
            self.assertEqual(u['start'], 0 if not i else units[i-1]['end'])

    def test_empty_heading_only_and_unrecognized_content_remain_judged(self):
        self.assertTrue(hasattr(candidate, 'context_spans'), 'contextual grouping missing')
        for text in ['', '# Denied\n\nRelated: [[Wiki Index]]\n', 'Body.\n\n# Pending',
                     '# Heading\ncontains a material assertion.\n\nMore.']:
            units = candidate.context_spans(text)
            self.assertTrue(units)
            self.assertEqual(''.join(u['text'] for u in units), text)
        self.assertEqual(len(candidate.context_spans('Body.\n\n# Pending')), 1)


class ContextPlanTests(fixtures.AssertionVerificationTests):
    def plan(self):
        return candidate.build_plan(documents=self.docs, claim=self.claim,
            comparison=self.comparison, query='Atlas retention', as_of='2026-10-19T12:00:00Z',
            model='jev-1.13.0', group_context=True, clarify_frame=True)

    def test_assertion_in_grouped_heading_still_needs_applicability(self):
        self.docs[1]['text'] = '# Atlas keeps thirty archives\n\nRelated: [[Wiki Index]]\n\nA release note.\n'
        plan = self.plan(); receipts = self.receipts(plan)
        t = next(t for t in plan['tasks'] if t['phase']=='assertions')
        self.assertEqual(len(t['questions']), 1)
        self.assertEqual(t['state']['assertion_spans'][0]['text'], self.docs[1]['text'])
        receipts[t['id']] = response(t, plan['model'], {'relation_0':'disagrees'})
        self.assertFalse(candidate.summarize(plan, receipts)['coverage']['complete'])
        follow = candidate.followups(plan, receipts)[0]
        self.assertEqual(follow['state']['assertion_spans'], t['state']['assertion_spans'])
        receipts[follow['id']] = response(follow, plan['model'], {'scope_0':'same', 'temporal_0':'active'})
        result = candidate.summarize(plan, receipts)
        self.assertTrue(result['coverage']['complete'])
        self.assertFalse(result['usable'])
