"""A mixed document can support a scoped claim without becoming globally current."""
import os
from unittest.mock import patch

from triage_test_support import GitVaultTestCase
from second_brain_mcp.read_verification import verify, questions_for
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault


class ScopedClient:
    def __init__(self):
        self.calls = []
        self.citation_choice = 'relevant'
        self.citation_confidence = .99
        self.claim_confidence = .99
        self.omit_citation = False

    def evaluate(self, state, questions):
        self.calls.append((state, questions))
        answers = {}
        for key, question in questions.items():
            if key.startswith('source_'):
                choice, confidence = 'unclear', .99
            elif key.startswith('citation_'):
                if self.omit_citation:
                    continue
                choice, confidence = self.citation_choice, self.citation_confidence
            else:
                choice, confidence = 'supported', self.claim_confidence
            answers[key] = dict(type='choice', choice=choice, confidence=confidence,
                                probabilities={c: float(c == choice) for c in question['criteria']})
        return dict(model='jev-1.13.0', answers=answers,
                    usage=dict(input_tokens=100, output_tokens=10))


class ClaimCitationTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.env = patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'})
        self.env.start(); self.addCleanup(self.env.stop)
        self.client = ScopedClient()
        self.vault = Vault(self.root, triage_config=TriageConfig(enabled=True), typesafe_client=self.client)
        self.write('wiki/policy.md', '---\nprivacy: personal\ntype: decision\n---\n'
                   'Current policy: retain one backup.\n\nHistorical policy: retained thirty backups.\n')
        self.claims = [dict(text='Retain one backup.', citation_paths=['wiki/policy.md'])]

    def check(self, **kwargs):
        args = dict(query='Current backup policy', evidence_paths=['wiki/policy.md'],
                    claims=self.claims, as_of='2026-10-19')
        args.update(kwargs)
        return verify(self.vault, **args)

    def test_mixed_document_allows_only_independently_applicable_current_claim(self):
        result = self.check()
        self.assertTrue(result['claims'][0]['usable'])
        self.assertFalse(result['sources'][0]['usable'])
        self.assertEqual(result['sources'][0]['judgment'], 'unclear')
        self.assertIn('Historical policy', self.client.calls[0][0]['sources'][0]['text'])

    def test_claim_free_cache_retains_document_wide_uncertainty(self):
        self.assertTrue(self.check()['claims'][0]['usable'])
        result = self.check(claims=[], allow_provider=False)
        self.assertTrue(result['cache_hit'])
        self.assertEqual(result['sources'][0]['judgment'], 'unclear')
        self.assertFalse(result['sources'][0]['usable'])
        self.assertEqual(len(self.client.calls), 1)

    def test_uncertain_or_historical_citations_still_withhold_supported_claim(self):
        for choice in ('unclear', 'historical', 'irrelevant'):
            with self.subTest(choice=choice):
                self.client.citation_choice = choice
                result = self.check(query='Current backup policy '+choice)
                self.assertFalse(result['claims'][0]['usable'])

    def test_citation_floor_and_claim_floor_are_not_lowered(self):
        self.client.citation_confidence = .59
        self.assertFalse(self.check()['claims'][0]['usable'])
        self.client.citation_confidence = .60
        self.client.claim_confidence = .94
        self.assertFalse(self.check(query='Policy second check')['claims'][0]['usable'])
        self.client.claim_confidence = .95
        self.assertTrue(self.check(query='Policy boundary check')['claims'][0]['usable'])

    def test_missing_citation_assessment_fails_closed(self):
        self.client.omit_citation = True
        result = self.check()
        self.assertFalse(result['claims'][0]['usable'])
        self.assertEqual(result['status'], 'unavailable')

    def test_every_citation_is_required_under_bounded_question_contract(self):
        docs = [dict(path=f'wiki/{i}.md') for i in range(8)]
        claims = [dict(text=f'Claim {i}', citation_paths=[d['path'] for d in docs]) for i in range(6)]
        questions = questions_for(docs, claims)
        self.assertEqual(len(questions), 20)
        self.assertEqual(len([k for k in questions if k.startswith('citation_')]), 6)
        instruction = questions['citation_0']['instructions']
        self.assertIn('every cited source', instruction)
        self.assertIn('requested_as_of', instruction)
        self.assertIn('all supplied sources', instruction)

    def test_different_claims_do_not_share_applicability(self):
        evaluate = self.client.evaluate
        def mixed(state, questions):
            result = evaluate(state, questions)
            if 'citation_1' in result['answers']:
                result['answers']['citation_1'].update(choice='historical',
                    probabilities={c: float(c == 'historical') for c in questions['citation_1']['criteria']})
            return result
        self.client.evaluate = mixed
        result = self.check(claims=[*self.claims, dict(text='Retain thirty backups.', citation_paths=['wiki/policy.md'])])
        self.assertEqual([c['usable'] for c in result['claims']], [True, False])

    def test_changed_source_invalidates_both_judgments(self):
        self.assertTrue(self.check()['claims'][0]['usable'])
        self.write('wiki/policy.md', 'Policy was withdrawn.')
        self.client.citation_choice = 'historical'
        self.assertFalse(self.check()['claims'][0]['usable'])
        self.assertEqual(len(self.client.calls), 2)
