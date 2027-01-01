"""Contradictory evidence stays inspectable without choosing a winner."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from jsonschema import validate

from second_brain_mcp.tool_contracts_updates import PROJECT_BRIEFING_SCHEMA
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault
from tests.test_project_briefing import write_page
from tests.test_read_verification import ChoiceClient


def claim(value, *, subject='Garden gate', relation='is', **fields):
    return {'subject': subject, 'relation': relation, 'value': value, **fields}


def structured(*items, indent=2):
    return '## Structured Claims\n```json\n' + json.dumps(
        items, indent=indent) + '\n```\n'


class BriefingConflictTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        write_page(self.root, 'wiki/projects/garden.md', title='Garden', scope='garden',
                   page_type='project')
        self.client = ChoiceClient()
        self.vault = Vault(self.root, typesafe_client=self.client,
                           triage_config=TriageConfig(enabled=True, credential_fingerprint='test'))

    def page(self, name, body, *, extra='', status='active', scope='garden', page_type='decision'):
        path = f'wiki/decisions/{name}.md'
        write_page(self.root, path, title=name, scope=scope, page_type=page_type, body=body,
                   extra=extra, status=status)
        return self.root / path

    def read(self, *, verify=False, as_of='2026-06-05', limit=10):
        with patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': str(int(verify))}):
            return self.vault.project_briefing('garden', as_of=as_of, limit=limit)

    def sides(self, result):
        self.assertEqual(len(result['conflicts']), 1)
        group = result['conflicts'][0]
        self.assertEqual(group['scope'], 'garden')
        citations = {c['id']: c for c in result['citations']}
        for item in group['items']:
            self.assertEqual(item['kind'], 'conflict')
            cid, = item['citation_ids']
            c = citations[cid]
            raw = (self.root / c['path']).read_bytes()
            self.assertEqual(c['content_sha256'], hashlib.sha256(raw).hexdigest())
            lines = raw.decode().splitlines(keepends=True)
            self.assertEqual(c['excerpt'], ''.join(lines[c['line_start'] - 1:c['line_end']]))
            self.assertIn(item['text'], c['excerpt'])
        return [item['text'] for item in group['items']]

    def test_dated_opposites_are_not_promoted_as_openings_or_sent_for_verification(self):
        left = 'Garden gate is enabled.'
        right = 'Garden gate is disabled.'
        self.page('North', '# North\n\nRelated: [[Garden]]\n\n' + left + '\n',
                  extra='valid_from: 2026-05-31')
        self.page('South', right + '\n', extra='valid_from: 2026-06-01\ntrust_zone: reviewed')
        before = {p: p.read_bytes() for p in self.root.rglob('*.md')}
        self.assertEqual(self.read(as_of='2026-05-31')['conflicts'], [])
        for verify in (True, False):
            result = self.read(verify=verify, limit=1)
            validate(result, PROJECT_BRIEFING_SCHEMA)
            self.assertEqual(self.sides(result), [left, right])
            self.assertEqual(result['current_decisions'], [])
        self.assertEqual(self.client.calls, [])
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob('*.md')})

    def test_structured_and_plain_opposites_share_a_group(self):
        self.page('a', structured(claim('enabled')))
        self.page('b', 'Garden gate is disabled.\n')
        result = self.read()
        a, b = self.sides(result)
        self.assertEqual(json.loads(a), claim('enabled'))
        self.assertEqual(b, 'Garden gate is disabled.')
        self.assertEqual(result['current_decisions'], [])

    def test_type_case_and_navigation_separators_preserve_visible_disagreements(self):
        write_page(self.root, 'wiki/projects/garden.md', title='Garden', scope='garden',
                   page_type='PROJECT', body='Garden gate is disabled.')
        for links in ('[[Garden]], [[Gate]]', '[[Garden]] and [[Gate]].',
                      '[[One]], [[Two]], and [[Three]].', '[[Garden]] [[Gate]]'):
            with self.subTest(links=links):
                self.page('a', 'Related: ' + links + '\n\nGarden gate is enabled.\n', page_type='Decision')
                result = self.read()
                self.assertEqual(self.sides(result), ['Garden gate is enabled.', 'Garden gate is disabled.'])
                self.assertEqual(result['current_decisions'], [])
                self.assertNotIn('Related:', result['evidence_overview']['items'][0]['text'])

    def test_no_inference_from_qualifications_examples_or_additive_statements(self):
        self.page('a', 'Garden gate is enabled.\n')
        for index, body in enumerate([
            'Garden gate is disabled for visitors.', 'Garden gate is disabled.\n\nOnly on Sundays.',
            '## Example\nGarden gate is disabled.', '    Garden gate is disabled.',
            '~~~\nGarden gate is disabled.\n~~~', '> Garden gate is disabled.',
            'If necessary, Garden gate is disabled.', 'Garden gate is disabled?',
            'Related: [[Garden]] only during [[Winter]]\n\nGarden gate is disabled.',
            'Garden gate uses a latch.', 'Garden gate uses a bolt.', 'Garden gate is green.',
            'Garden gate is enabled.', 'Garden gates are disabled.',
        ]):
            self.page(str(index), body + '\n')
        self.page('log', 'Garden gate is disabled.', page_type='log')
        self.page('other', 'Garden gate is disabled.', scope='orchard')
        self.page('draft', 'Garden gate is disabled.', status='draft')
        self.page('retracted', 'Garden gate is disabled.', extra='retracted_at: 2026-05-31')
        self.page('closed', 'Garden gate is disabled.', status='closed')
        self.assertEqual(self.read()['conflicts'], [])

    def test_supersession_and_exclusive_end_resolve_only_at_the_boundary(self):
        self.page('old', 'Garden gate is enabled.', extra='valid_from: 2026-05-01')
        self.page('parallel', 'Garden gate is disabled.', extra='valid_until: 2026-06-01')
        self.page('new', 'Garden gate is disabled.',
                  extra='valid_from: 2026-06-01\nsupersedes: wiki/decisions/old.md')
        self.assertEqual(len(self.sides(self.read(as_of='2026-05-31'))), 2)
        result = self.read(as_of='2026-06-01')
        self.assertEqual(result['conflicts'], [])
        self.assertEqual([i['text'] for i in result['current_decisions']], ['Garden gate is disabled.'])

    def test_escaped_multiline_claims_cite_exact_current_object_and_scope(self):
        left = claim('север', subject='Ворота', relation='режим', valid_from='2026-06-01')
        right = dict(left, value='юг')
        path = self.page('a', 'A stray mention of север.\n\n' + structured(
            None, {}, dict(left, valid_until='2026-06-05'), dict(left, scope='Garden'),
            dict(left, valid_from='2026-06-06'), left, left))
        path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        self.page('b', structured(right))
        result = self.read()
        self.assertEqual([json.loads(s) for s in self.sides(result)], [left, right])
        self.assertEqual([json.loads(i['text']) for i in result['current_decisions']],
                         [dict(left, scope='Garden')])

    def test_shared_line_does_not_mix_claims_or_reintroduce_a_conflict(self):
        left, right, separate = claim('east'), claim('west'), claim('red', subject='Hose')
        self.page('single', 'Garden gate faces east.\n\n' + structured(left, separate, right, indent=None))
        result = self.read()
        self.assertEqual([json.loads(s) for s in self.sides(result)], [left, right])
        self.assertEqual([json.loads(i['text']) for i in result['current_decisions']], [separate])

    def test_literal_groups_keep_distinct_numbers_and_preserve_punctuation(self):
        self.page('a', structured(claim('1', relation='limit'), claim('red', subject='C++'),
                                   claim('1.0', subject='Depth'), claim('red', subject='Вход')))
        self.page('b', structured(claim('10', relation='limit'), claim('blue', subject='C#'),
                                   claim('1.00', subject='Depth'), claim('blue', subject='Выход')))
        result = self.read()
        self.assertEqual([json.loads(s)['value'] for s in self.sides(result)], ['1', '10'])
        self.assertEqual(len(result['current_decisions']), 6)

    def test_explicit_negation_and_matching_units(self):
        self.page('a', 'Garden gate is allowed.')
        self.page('b', 'Garden gate is not allowed.')
        self.page('c', structured(claim('10 ms', subject='Delay')))
        self.page('d', structured(claim('110 ms', subject='Delay')))
        result = self.read()
        self.assertEqual([g['subject'] for g in result['conflicts']], ['Delay', 'Garden gate'])
        self.assertEqual([len(g['items']) for g in result['conflicts']], [2, 2])
        self.assertEqual(result['current_decisions'], [])

    def test_group_limit_keeps_both_sides_and_suppresses_every_disputed_value(self):
        for name in ('Hose', 'Gate'):
            for state in ('on', 'off'):
                self.page(f'{name}-{state}', f'{name} is {state}.')
        result = self.read(limit=1)
        self.assertEqual(self.sides(result), ['Gate is off.', 'Gate is on.'])
        self.assertEqual(result['current_decisions'], [])
        self.assertTrue(result['coverage']['truncated'])
        self.assertEqual(len(result['citations']), 2)

    def test_inactive_or_unreviewed_records_cannot_create_a_dispute(self):
        self.page('approved', structured(claim('enabled')))
        for status in ('closed', 'archived', 'resolved', 'draft', 'done'):
            self.page(status, structured(claim('disabled')), status=status)
        for status in ('retracted', 'withdrawn', 'superseded'):
            self.page(status, structured(claim('disabled', status=status)))
        self.page('review', 'Garden gate is disabled.', extra='review_required: true')
        self.page('review-pending', structured(claim('disabled')), extra='review_required: true')
        result = self.read()
        self.assertEqual(result['conflicts'], [])
        self.assertEqual([json.loads(i['text']) for i in result['current_decisions']], [claim('enabled')])
        self.assertNotIn('uncited_conflict', result['warnings'])

    def test_outgoing_replacement_link_allows_an_as_of_dispute_before_transition(self):
        self.page('earlier', 'Garden gate is enabled.',
                  extra='valid_from: 2026-05-01\nsuperseded_by: wiki/decisions/later.md')
        self.page('other', 'Garden gate is disabled.')
        self.page('later', 'Garden gate is disabled.', extra='valid_from: 2026-06-01')
        self.assertEqual(len(self.sides(self.read(as_of='2026-05-31'))), 2)
        self.assertEqual(self.read(as_of='2026-06-01')['conflicts'], [])

    def test_draft_or_retracted_replacement_cannot_settle_a_disagreement(self):
        self.page('earlier', 'Garden gate is enabled.',
                  extra='valid_from: 2026-05-01\nsuperseded_by:\n  - wiki/decisions/later.md')
        self.page('other', 'Garden gate is disabled.')
        for status, extra in [('draft', ''), ('active', 'review_required: true'),
                              ('active', 'retracted_at: 2026-06-01'),
                              ('active', 'trust_zone: protected'), ('archived', '')]:
            with self.subTest(status=status, extra=extra):
                self.page('later', 'Garden gate is disabled.', status=status,
                          extra='valid_from: 2026-06-01\nsupersedes: wiki/decisions/earlier.md\n' + extra)
                for as_of in ('2026-05-31', '2026-06-01'):
                    result = self.read(as_of=as_of)
                    self.assertEqual(self.sides(result), ['Garden gate is enabled.', 'Garden gate is disabled.'])
                    self.assertEqual(result['current_decisions'], [])

    def test_recall_and_briefing_share_as_of_rules_without_mutating_cached_claims(self):
        a = self.page('old', structured(claim('enabled')),
                      extra='valid_from: 2026-05-01\nsuperseded_by: wiki/decisions/new.md')
        b = self.page('parallel', structured(claim('disabled')))
        self.page('new', structured(claim('disabled')), extra='valid_from: 2026-06-01')
        matches = [{'path': p.relative_to(self.root).as_posix(), 'title': p.stem,
                    'score': 1.0, 'snippets': []} for p in (a, b)]
        with patch.object(Vault, 'search_wiki', return_value=matches):
            for as_of, count in [('2026-05-31', 1), ('2026-06-01', 0), ('2026-05-31', 1)]:
                result = self.vault.recall_context(
                    'Garden gate', scope='garden', as_of=as_of, limit=3, include_recent=False,
                    include_semantic=False, include_derived_signals=False, refresh_index=False)
                self.assertEqual(len(result['conflicts']), count)
                self.assertEqual(len(self.read(as_of=as_of)['conflicts']), count)

    def test_shared_line_omits_inactive_objects_from_the_decision(self):
        live = claim('green', subject='Garden hose')
        expired = claim('east', valid_until='2026-06-05')
        self.page('multi', structured(live, expired, indent=None))
        row, = self.read()['current_decisions']
        self.assertEqual(json.loads(row['text']), live)

    def test_compact_array_is_one_span_even_with_verification_enabled(self):
        from second_brain_mcp.project_briefing_content import _decision_claims
        from second_brain_mcp.vault_briefing import BriefingService, _document_source
        items = [claim('green', subject='Garden hose'), claim('north', subject='Water tank')]
        path = self.page('multi', structured(*items, indent=None), extra='valid_from: 2026-06-01')
        name = path.relative_to(self.root).as_posix()
        source = _document_source(name, path.read_bytes())
        candidate = BriefingService.candidate(source)
        rows = _decision_claims([candidate], {name: source}, set(), {}, '2026-06-05', warnings=[])
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0][2]['text']), items)
        result = self.read(verify=True)
        self.assertEqual([json.loads(i['text']) for i in result['current_decisions']], [items])
        self.assertEqual(len(self.client.calls[0][0]['claims']), 1)

    def test_same_line_with_distinct_dates_keeps_separate_claim_times(self):
        a = claim('green', subject='Garden hose', valid_from='2026-04-01')
        b = claim('north', subject='Water tank', valid_from='2026-05-01')
        self.page('multi', structured(a, b, indent=None))
        self.assertEqual([(i['effective_at'], json.loads(i['text'])) for i in self.read()['current_decisions']],
                         [(b['valid_from'], b), (a['valid_from'], a)])

    def test_compound_opening_cannot_repeat_a_disputed_fact_in_either_order(self):
        self.page('a', structured(claim('enabled')))
        self.page('b', structured(claim('disabled')))
        gate = 'Garden gate is enabled.'
        lamp = 'Garden lamp is red.'
        extra = 'valid_from: 2026-06-01'
        for line in (gate + ' ' + lamp, lamp + ' ' + gate):
            self.page('compound', line + '\n', extra=extra)
            for verify in (False, True):
                with self.subTest(line=line, verify=verify):
                    result = self.read(verify=verify)
                    self.assertEqual(len(self.sides(result)), 2)
                    self.assertEqual(result['current_decisions'], [])
                    self.assertFalse(self.client.calls)
        for line in (lamp, 'Garden gate is enabled in summer. ' + lamp):
            self.page('compound', gate + '\n\n' + line + '\n', extra=extra)
            self.assertEqual([i['text'] for i in self.read()['current_decisions']], [line])

    def test_periods_within_a_disputed_name_survive_compound_line_checks(self):
        for name in ('A.B.', 'A. B. Services', 'Garden v2.1'):
            self.page('a', structured(claim('enabled', subject=name)))
            self.page('b', structured(claim('disabled', subject=name)))
            for opening in (f'{name} is enabled. Lamp is red.', f'Lamp is red. {name} is enabled.'):
                with self.subTest(name=name, opening=opening):
                    self.page('c', opening, extra='valid_from: 2026-06-01')
                    for verify in (False, True):
                        result = self.read(verify=verify)
                        self.assertEqual(len(self.sides(result)), 2)
                        self.assertEqual(result['current_decisions'], [])
                        self.assertFalse(self.client.calls)
            qualified = f'Other {name} is enabled. Lamp is red.'
            self.page('c', qualified)
            self.assertEqual([i['text'] for i in self.read()['current_decisions']], [qualified])

    def test_prose_sharing_a_subject_and_value_keeps_its_own_citation(self):
        records = [claim('amber', subject='Lamp', relation='uses'), claim('north', subject='Gate')]
        prose = 'Lamp is amber.'
        path = self.page('multi', structured(*records, indent=None) + '\n' + prose + '\n')
        result = self.read()
        self.assertEqual(len(result['current_decisions']), 2)
        by_text = {item['text']: item for item in result['current_decisions']}
        citation, = [c for c in result['citations'] if c['id'] in by_text[prose]['citation_ids']]
        self.assertEqual(citation['excerpt'], prose + '\n')
        self.assertEqual(citation['line_start'], len(path.read_text().splitlines()))

    def test_quoted_or_blockquoted_disputes_stay_out_of_decision_text(self):
        for subject in ('Garden gate', 'A.B.'):
            self.page('a', structured(claim('enabled', subject=subject)))
            self.page('b', structured(claim('disabled', subject=subject)))
            text = f'{subject} is enabled.'
            for quoted in (f'> {text}', f'>> “{text}”', f'“{text}”', f'"{text}"', f"'{text}'",
                           f'«{text}»', f'“{text[:-1]}”.', f'**{text}**', f'- > {text}'):
                for line in (f'{quoted} Lamp is red.', f'Lamp is red. {quoted}'):
                    with self.subTest(line=line):
                        self.page('quote', line, extra='valid_from: 2026-06-01')
                        result = self.read(verify=True)
                        self.assertEqual(len(self.sides(result)), 2)
                        self.assertEqual(result['current_decisions'], [])
                        self.assertFalse(self.client.calls)

    def test_quotation_alone_is_not_a_new_disagreement(self):
        self.page('a', 'Garden gate is disabled.')
        for quoted in ('> Garden gate is enabled.', '“Garden gate is enabled.”', '"Garden gate is enabled."'):
            self.page('quote', quoted)
            self.assertEqual(self.read()['conflicts'], [])

    def test_protected_goal_offers_checkboxes_without_promoting_claims_or_restricted_tasks(self):
        self.page('gate', structured(claim('enabled')))
        self.page('goal', '- [ ] Check the hinge.\n\n' + structured(claim('disabled')), page_type='goal')
        self.page('other', '- [ ] Restricted item.\n', page_type='goal', extra='privacy: sensitive')
        result = self.read()
        self.assertFalse(result['conflicts'])
        self.assertEqual([i['text'] for i in result['next_actions']], ['- [ ] Check the hinge.'])
        self.assertNotIn('disabled', json.dumps(result))
        self.assertNotIn('Restricted item', json.dumps(result))

    def test_mixed_case_protected_goals_respect_explicit_tracking(self):
        self.page('a', '- [ ] Water seedlings.\n', page_type='Goal', extra='trust_zone: Protected')
        self.page('b', '- [ ] Untracked item.\n', page_type='GOAL', extra='task_tracking: explicit')
        self.assertEqual([item['text'] for item in self.read()['next_actions']], ['- [ ] Water seedlings.'])

    def test_explicit_dispute_does_not_include_a_past_or_unrelated_prose_match(self):
        self.page('past', structured(claim('east', valid_until='2026-06-01')))
        self.page('a', structured(claim('east')))
        self.page('b', structured(claim('west')))
        self.page('example', '## Example\nGarden gate is east.')
        self.page('unrelated', structured(claim('west', scope='other')))
        result = self.read()
        self.assertEqual([json.loads(s) for s in self.sides(result)], [claim('east'), claim('west')])
        self.assertEqual([json.loads(i['text']) for i in result['current_decisions']],
                         [claim('west', scope='other')])

    def test_no_restricted_claims_in_citations_decisions_or_warnings(self):
        self.page('left', structured(claim('enabled')))
        for name, extra in [('private', 'privacy: sensitive'), ('external', 'trust_zone: external'),
                            ('protected', 'trust_zone: protected')]:
            self.page(name, structured(claim('restricted-marker')), extra=extra)
        self.page('restricted', 'password: ' + 'example123\n' + structured(claim('restricted-marker')))
        for verify in (False, True):
            result = self.read(verify=verify)
            self.assertEqual(result['conflicts'], [])
            self.assertNotIn('restricted-marker', json.dumps(result))
            self.assertEqual(result['coverage']['documents_in_scope'], 5)
            if verify:
                self.assertEqual(result['current_decisions'], [])
                self.assertEqual(self.client.calls, [])

    def test_conflict_only_source_change_invalidates_pair_and_prunes_citations(self):
        self.page('a', structured(claim('enabled')))
        outside_overview = self.page('b', structured(claim('disabled')))

        def change_source(context, result, *args, **kwargs):
            self.assertEqual(len(result['conflicts']), 1)
            self.assertEqual(result['evidence_overview']['returned'], 1)
            outside_overview.write_text('Changed.\n')
            return result

        with patch('second_brain_mcp.read_verification_views.verified_briefing', side_effect=change_source):
            result = self.read(verify=True, limit=1)
        self.assertEqual(result['conflicts'], [])
        self.assertIn('conflict_source_changed', result['warnings'])
        self.assertNotIn('overview_source_changed', result['warnings'])
        overview_item, = result['evidence_overview']['items']
        self.assertEqual([c['id'] for c in result['citations']], overview_item['citation_ids'])

    def test_protected_person_remains_context_without_supplying_a_conflict(self):
        self.page('policy', 'Garden gate is enabled.')
        self.page('owner', structured(claim('disabled')), page_type='person', extra='privacy: personal')
        result = self.read(verify=True)
        self.assertEqual(result['conflicts'], [])
        self.assertEqual(len(result['current_decisions']), 1)
        self.assertEqual(result['evidence_overview']['source_count'], 3)
        self.assertTrue(result['verification']['coverage']['complete'])
        self.assertEqual(len(self.client.calls[0][0]['sources']), 3)
        self.assertEqual({c['path'] for c in result['citations']}, {'wiki/decisions/policy.md'})

    def test_change_to_unrelated_overview_preserves_still_cited_conflict(self):
        page = self.page('a', 'A log entry.\n', page_type='log')
        self.page('left', 'Garden gate is enabled.\n')
        self.page('right', 'Garden gate is disabled.\n')

        def edit_log(context, result, *args, **kwargs):
            page.write_text('Updated log entry.\n')
            return result

        with patch('second_brain_mcp.read_verification_views.verified_briefing', side_effect=edit_log):
            result = self.read(verify=True, limit=1)
        self.assertEqual(len(self.sides(result)), 2)
        self.assertNotIn('conflict_source_changed', result['warnings'])
        self.assertEqual(result['evidence_overview']['status'], 'unavailable')
        self.assertEqual(len(result['citations']), 2)

    def test_disappearing_side_removes_only_its_group_and_warning(self):
        for subject in ('Gate', 'Lamp'):
            for value in ('enabled', 'disabled'):
                self.page(subject + value, structured(claim(value, subject=subject)))

        def remove_source(context, result, *args, **kwargs):
            (self.root / 'wiki/decisions/Gatedisabled.md').unlink()
            return result

        with patch('second_brain_mcp.read_verification_views.verified_briefing', side_effect=remove_source):
            result = self.read(verify=True)
        self.assertEqual(len(self.sides(result)), 2)
        self.assertEqual(result['conflicts'][0]['subject'], 'Lamp')
        self.assertIn('conflict_source_changed', result['warnings'])
        self.assertIn('explicit_conflict:garden:Lamp:is_a', result['warnings'])
        self.assertNotIn('explicit_conflict:garden:Gate:is_a', result['warnings'])
        self.assertEqual(len(result['citations']), 2)
