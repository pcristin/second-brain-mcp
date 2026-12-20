"""Daily summaries must not promote old or incompletely checked evidence."""
from __future__ import annotations

import os
from unittest.mock import patch

from second_brain_test_support import VaultTestCase
from test_project_briefing import write_page
from test_read_verification import ChoiceClient
from triage_test_support import GitVaultTestCase
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault
from second_brain_mcp.read_verification_views import verified_briefing


class DailyBriefingTests(VaultTestCase):
    def test_current_decisions_prefer_recent_eligible_evidence_before_limit(self):
        _, root = self.make_root()
        write_page(root, 'wiki/projects/atlas.md', title='Atlas',
                   page_type='project', scope='atlas')
        for day, subject in [('2026-06-01', 'Archive'),
                             ('2026-09-01', 'Gateway'), ('2026-10-01', 'Worker')]:
            write_page(root, f'wiki/decisions/{subject}.md', title=subject,
                       page_type='decision', scope='atlas',
                       extra=f'created: {day}', body=f'{subject} uses SQLite.\n')
        result = Vault(root).project_briefing('atlas', limit=2)
        texts = [item['text'] for item in result['current_decisions']]
        self.assertEqual(texts, ['Worker uses SQLite.', 'Gateway uses SQLite.'])
        self.assertTrue(result['coverage']['truncated'])

    def test_one_source_span_does_not_consume_multiple_decision_slots(self):
        _, root = self.make_root()
        write_page(root, 'wiki/projects/atlas.md', title='Atlas',
                   page_type='project', scope='atlas')
        write_page(root, 'wiki/decisions/current.md', title='Current',
                   page_type='decision', scope='atlas', extra='created: 2026-10-01',
                   body='## Structured Claims\n```json\n'
                   '[{"subject":"Gateway","relation":"uses","value":"SQLite"},'
                   '{"subject":"Worker","relation":"uses","value":"Redis"}]\n```\n')
        result = Vault(root).project_briefing('atlas', limit=5)
        self.assertEqual(len(result['current_decisions']), 1)
        decision_ids = {identifier for item in result['current_decisions']
                        for identifier in item['citation_ids']}
        decision_citations = [citation for citation in result['citations']
                              if citation['id'] in decision_ids]
        self.assertEqual(len(decision_ids), 1)
        self.assertEqual(len(decision_citations), 1)
        self.assertEqual(decision_citations[0]['line_start'], decision_citations[0]['line_end'])
        self.assertEqual(decision_citations[0]['excerpt'].rstrip('\r\n'),
                         result['current_decisions'][0]['text'])


class BriefingCoverageTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'})
        env.start()
        self.addCleanup(env.stop)
        self.vault = Vault(self.root, typesafe_client=ChoiceClient(),
                           triage_config=TriageConfig(enabled=True, mode='automatic',
                                                     credential_fingerprint='test'))
        self.write('wiki/new.md', '---\nprivacy: personal\n---\nAtlas was deployed successfully.')

    def briefing(self):
        item = {'text': 'Atlas was deployed successfully.', 'citation_ids': ['new'],
                'kind': 'decision', 'effective_at': ''}
        return {'current_decisions': [item], 'next_actions': [], 'changes': [],
                'open_questions': [], 'conflicts': [], 'warnings': [],
                'coverage': {'truncated': False}, 'citations': [
                    {'id': 'new', 'path': 'wiki/new.md',
                     'content_sha256': self.hash('wiki/new.md')}]}

    def test_unexamined_counterevidence_never_leaves_claim_usable(self):
        context = ['wiki/new.md']
        for i in range(8):
            path = f'wiki/context-{i}.md'
            self.write(path, f'---\nprivacy: personal\n---\nContext {i}.')
            context.append(path)
        result = verified_briefing(self.vault, self.briefing(),
                                  'Is Atlas deployed?', '', context_paths=context)
        self.assertEqual(result['current_decisions'], [])
        verification = result['verification']
        self.assertFalse(verification['coverage']['complete'])
        self.assertEqual(verification['coverage']['requested_sources'], 9)
        self.assertTrue(all(not claim['usable'] for claim in verification['claims']))
        self.assertIn('briefing_counterevidence_incomplete', verification['warnings'])
        self.assertTrue(verification['withheld_items'])
        self.assertEqual(self.vault.typesafe_client.calls, [])

    def test_excluded_context_is_also_incomplete_counterevidence(self):
        self.write('wiki/private.md', '---\nprivacy: sensitive\n---\nAtlas was stopped.')
        result = verified_briefing(self.vault, self.briefing(), 'Is Atlas deployed?', '',
                                  context_paths=['wiki/new.md', 'wiki/private.md'])
        self.assertEqual(result['current_decisions'], [])
        self.assertFalse(result['verification']['coverage']['complete'])

    def test_document_scan_gaps_prevent_current_claims_without_provider_cost(self):
        for warning in ('document_scan_truncated', 'project_document_scan_truncated',
                        'document_unreadable:wiki/unknown.md'):
            with self.subTest(warning=warning):
                briefing = self.briefing()
                briefing['warnings'] = [warning]
                briefing['coverage']['truncated'] = True
                result = verified_briefing(self.vault, briefing, 'Is Atlas deployed?', '',
                                          context_paths=['wiki/new.md'])
                self.assertEqual(result['current_decisions'], [])
                self.assertFalse(result['verification']['coverage']['complete'])
                self.assertTrue(all(not claim['usable'] for claim in result['verification']['claims']))
        self.assertEqual(self.vault.typesafe_client.calls, [])

    def test_output_limit_alone_does_not_withhold_fully_checked_claim(self):
        briefing = self.briefing()
        briefing['coverage']['truncated'] = True
        result = verified_briefing(self.vault, briefing, 'Is Atlas deployed?', '',
                                  context_paths=['wiki/new.md'])
        self.assertEqual(len(result['current_decisions']), 1)
        self.assertTrue(result['verification']['claims'][0]['usable'])

    def test_public_briefing_withholds_when_scan_omits_counterevidence(self):
        write_page(self.root, 'wiki/a-project.md', title='Atlas',
                   page_type='project', scope='atlas')
        write_page(self.root, 'wiki/b-decision.md', title='Production',
                   page_type='decision', scope='atlas', body='Atlas uses production.\n')
        write_page(self.root, 'wiki/c-counterevidence.md', title='Staging',
                   page_type='decision', scope='atlas', body='Atlas uses staging.\n')
        with patch('second_brain_mcp.vault_briefing.MAX_BRIEFING_DOCUMENTS', 2):
            result = self.vault.project_briefing('atlas')
        self.assertIn('document_scan_truncated', result['warnings'])
        self.assertEqual(result['current_decisions'], [])
        self.assertEqual(result['verification']['status'], 'partial')
        self.assertTrue(result['verification']['withheld_items'])
        self.assertEqual(self.vault.typesafe_client.calls, [])

    def test_executor_returns_incomplete_briefing_for_more_than_eight_sources(self):
        from second_brain_mcp.tool_executor import ToolExecutor

        write_page(self.root, 'wiki/projects/atlas.md', title='Atlas',
                   page_type='project', scope='atlas')
        for index in range(8):
            write_page(self.root, f'wiki/decisions/decision-{index}.md',
                       title=f'Decision {index}', page_type='decision', scope='atlas',
                       body=f'Service{index} uses production.\n')
        response = ToolExecutor(self.vault).execute(
            'project_briefing', {'project': 'atlas', 'limit': 8})

        self.assertFalse(response.is_error, response.content)
        result = response.structured_content
        verification = result['verification']
        self.assertEqual(result['current_decisions'], [])
        self.assertEqual(verification['status'], 'partial')
        self.assertEqual(verification['coverage'], {
            'requested_sources': 9, 'examined_sources': 0, 'complete': False})
        self.assertEqual(len(verification['withheld_items']), 8)
        self.assertLessEqual(len(verification['sources']), 8)
        self.assertLessEqual(len(verification['claims']), 6)
        self.assertTrue(all(not claim['usable'] for claim in verification['claims']))
        self.assertEqual(self.vault.typesafe_client.calls, [])

    def test_briefing_counterevidence_count_does_not_relax_verification_limits(self):
        from copy import deepcopy
        from second_brain_mcp.judgment_contracts import VERIFICATION_OUTPUT_SCHEMA
        from second_brain_mcp.read_verification import empty_response
        from second_brain_mcp.schema_validation import SchemaValidationError, validate_schema
        from second_brain_mcp.tool_contracts_updates import BRIEFING_VERIFICATION_SCHEMA

        paths = [f'wiki/context-{index}.md' for index in range(8)]
        claims = [{'text': f'Claim {index}', 'citation_paths': [paths[0]]} for index in range(6)]
        verification = empty_response(paths, claims, 'partial', [])
        validate_schema(verification, VERIFICATION_OUTPUT_SCHEMA)
        verification['coverage']['requested_sources'] = 9
        with self.assertRaises(SchemaValidationError):
            validate_schema(verification, VERIFICATION_OUTPUT_SCHEMA)
        verification.update(checked_sections=['current_decisions'], withheld_items=[])
        validate_schema(verification, BRIEFING_VERIFICATION_SCHEMA)
        # Incremental briefings can report coverage across multiple bounded calls.
        verification['coverage']['examined_sources'] = 9
        validate_schema(verification, BRIEFING_VERIFICATION_SCHEMA)
        for field in ('sources', 'claims', 'citation_paths'):
            invalid = deepcopy(verification)
            if field == 'citation_paths':
                invalid['claims'][0][field] = [*paths, 'wiki/ninth.md']
            else:
                invalid[field].append(deepcopy(invalid[field][0]))
            with self.subTest(field=field), self.assertRaises(SchemaValidationError):
                validate_schema(invalid, BRIEFING_VERIFICATION_SCHEMA)

    def test_source_generation_change_invalidates_exposed_claim_flags(self):
        result = verified_briefing(self.vault, self.briefing(), 'Is Atlas deployed?', '',
                                  expected_generation=-1)
        self.assertEqual(result['current_decisions'], [])
        self.assertFalse(result['verification']['claims'][0]['usable'])
