"""Complete counterevidence, incremental recovery and claim isolation."""
import copy
import importlib.util
import os
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from test_read_verification import ChoiceClient
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault
from second_brain_mcp.read_verification_views import verified_briefing


class ProjectVerificationChecks:
    """Shared fixtures and guarantees for both verification strategies."""

    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'})
        env.start(); self.addCleanup(env.stop)
        self.client = ChoiceClient()
        self.vault = Vault(self.root, typesafe_client=self.client,
                           triage_config=TriageConfig(enabled=True, credential_fingerprint='test'))
        self.paths = ['wiki/new.md'] + [f'wiki/context-{i}.md' for i in range(19)]
        for path in self.paths:
            self.write(path, '---\nprivacy: personal\n---\nAtlas was deployed successfully.\n')

    def data(self, texts=None):
        texts = texts or ['Atlas was deployed successfully.']
        return {'current_decisions': [dict(text=t, citation_ids=['c'], kind='decision', effective_at='')
                                     for t in texts], 'next_actions': [], 'warnings': [],
                'coverage': {'truncated': False}, 'citations': [
                    {'id': 'c', 'path': 'wiki/new.md', 'content_sha256': self.hash('wiki/new.md')}]}

    def view(self, data=None):
        return verified_briefing(self.vault, data or self.data(), 'State of Atlas',
                                 '2026-10-19', context_paths=self.paths)

    def drain(self, count=20):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.project_state_worker'),
                             'durable project verification worker is missing')
        from second_brain_mcp.project_state_worker import advance
        return advance(self.vault, max_batches=count)

    def test_one_rejected_claim_does_not_suppress_other_checked_claim(self):
        data = self.data(['unsupported assertion', 'Atlas was deployed successfully.'])
        self.view(copy.deepcopy(data)); self.drain()
        final = self.view(copy.deepcopy(data))
        self.assertEqual([r['text'] for r in final['current_decisions']],
                         ['Atlas was deployed successfully.'])
        self.assertFalse(final['verification']['claims'][0]['usable'])
        self.assertTrue(final['verification']['claims'][1]['usable'])

    def test_source_edit_and_membership_addition_invalidate_cached_truth(self):
        self.view(); self.drain()
        self.assertTrue(self.view()['current_decisions'])
        self.write(self.paths[-1], 'Atlas has been stopped.')
        self.assertEqual(self.view()['current_decisions'], [])
        self.drain()
        self.paths.append('wiki/late.md'); self.write(self.paths[-1], 'Late correction.')
        self.assertEqual(self.view()['current_decisions'], [])

    def test_sensitive_counterevidence_blocks_without_sending_it(self):
        self.write(self.paths[-1], '---\nprivacy: sensitive\n---\nAtlas stopped.')
        self.view(); self.drain()
        self.assertEqual(self.view()['current_decisions'], [])
        self.assertEqual(self.client.calls, [])

    def test_long_citation_and_context_are_hash_bound_through_the_worker(self):
        self.write(self.paths[0], 'Field notes. ' * 1000 + 'Atlas was deployed successfully.')
        tail = '観測記録 ' * 1000 + 'Deployment confirmed.'
        self.write(self.paths[-1], tail)
        self.assertFalse(self.view()['current_decisions'])
        self.drain()
        final = self.view()
        self.assertTrue(final['current_decisions'])
        self.assertTrue(final['verification']['coverage']['complete'])
        sent = {d['path']: d for state, _ in self.client.calls for d in state['sources']}
        self.assertEqual(set(sent), set(self.paths))
        self.assertEqual(sent[self.paths[-1]]['text'], tail)
        for path in (self.paths[0], self.paths[-1]):
            self.assertEqual(sent[path]['sha256'], self.hash(path))
        self.write(self.paths[-1], tail + ' Correction.')
        self.assertFalse(self.view()['current_decisions'])

    def test_sensitive_tail_blocks_every_project_batch(self):
        self.write(self.paths[-1], 'ordinary text ' * 1000 + '\npassword=example123\n')
        result = self.view()
        self.drain()
        self.assertFalse(result['current_decisions'])
        self.assertIn('project_evidence_unavailable:source_excluded', result['verification']['warnings'])
        self.assertFalse(self.client.calls)

    def test_change_after_worker_snapshot_prevents_dispatch(self):
        from second_brain_mcp import project_state_worker as worker
        self.write(self.paths[0], 'observation ' * 1100)
        self.view()
        original = worker.project_snapshot

        def edit_after_read(*args):
            snapshot = original(*args)
            self.write(self.paths[0], 'observation ' * 1100 + 'Correction.')
            return snapshot

        with patch.object(worker, 'project_snapshot', edit_after_read):
            self.drain(1)
        self.assertFalse(self.client.calls)
        self.assertFalse(self.view()['current_decisions'])

    def test_changed_citation_hash_is_never_exposed_as_verified(self):
        data = self.data(); data['citations'][0]['content_sha256'] = '0' * 64
        self.view(copy.deepcopy(data)); self.drain()
        self.assertEqual(self.view(copy.deepcopy(data))['current_decisions'], [])

    def test_late_counterevidence_rejects_claim_after_earlier_support(self):
        self.write(self.paths[-1], 'History. ' * 1500 + 'Atlas has stopped; this contradicts deployment.')
        original = self.client.evaluate
        def evaluate(state, questions):
            result = original(state, questions)
            if any('has stopped' in d['text'] for d in state['sources']):
                result['answers']['claim_0'].update(choice='contradicted',
                    probabilities={'supported': 0, 'contradicted': 1, 'insufficient': 0})
            return result
        self.client.evaluate = evaluate
        self.view(); self.drain()
        final = self.view()
        self.assertFalse(final['current_decisions'])
        self.assertEqual(final['verification']['claims'][0]['judgment'], 'contradicted')


class ProjectStateTests(ProjectVerificationChecks, GitVaultTestCase):
    def test_large_project_remains_unchecked_until_all_batches_complete(self):
        first = self.view()
        self.assertEqual(first['current_decisions'], [])
        self.assertEqual(self.client.calls, [])
        self.drain(1)
        self.assertEqual(self.view()['current_decisions'], [])
        self.drain()
        final = self.view()
        self.assertEqual(len(final['current_decisions']), 1)
        self.assertTrue(final['verification']['coverage']['complete'])
        self.assertEqual(final['verification']['coverage']['examined_sources'], 20)
        sent = {d['path'] for state, _ in self.client.calls for d in state['sources']}
        self.assertEqual(sent, set(self.paths))

    def test_uncertain_source_stops_only_its_claim_without_claiming_full_coverage(self):
        uncertain = 'Atlas was deployed successfully.'
        independent = 'Atlas deployment succeeded.'
        data = self.data([uncertain, independent])
        original = self.client.evaluate

        def evaluate(state, questions):
            result = original(state, questions)
            if state['claims'][0]['text'] == uncertain and sum(
                    call['claims'][0]['text'] == uncertain for call, _ in self.client.calls) == 1:
                result['answers']['citation_0']['confidence'] = .4
            return result

        self.client.evaluate = evaluate
        self.view(copy.deepcopy(data))
        self.drain(1)
        interim = self.view(copy.deepcopy(data))
        self.assertFalse(interim['verification']['claims'][0]['usable'])
        self.assertEqual(interim['verification']['claims'][1]['judgment'], 'unchecked')
        self.drain()
        final = self.view(copy.deepcopy(data))
        calls = [state['claims'][0]['text'] for state, _ in self.client.calls]
        self.assertEqual(calls.count(uncertain), 1)
        self.assertEqual(calls.count(independent), 3)
        self.assertEqual([row['text'] for row in final['current_decisions']], [independent])
        verification = final['verification']
        self.assertFalse(verification['claims'][0]['usable'])
        self.assertTrue(verification['claims'][1]['usable'])
        self.assertFalse(verification['coverage']['complete'])
        self.assertEqual(verification['progress']['claims'][0]['examined_sources'], 8)
        self.assertEqual(verification['progress']['claims'][1]['examined_sources'], 20)
        self.assertEqual(verification['progress']['state'], 'complete')
        self.assertEqual(verification['progress']['completed_batches'], 4)
        self.assertEqual(verification['progress']['total_batches'], 6)

    def test_restart_resumes_completed_batches_without_repeating_provider_calls(self):
        self.view(); self.drain(1); count = len(self.client.calls)
        self.vault = Vault(self.root, typesafe_client=self.client, triage_config=self.vault.triage_config)
        self.view(); self.drain(1)
        self.assertEqual(len(self.client.calls), count + 1)

    def test_long_note_in_small_briefing_does_not_expand_explicit_answer_limit(self):
        self.paths = self.paths[:2]
        self.write(self.paths[0], 'x' * 12001)
        explicit = self.vault.verify_answer(query='State of Atlas', evidence_paths=self.paths[:1])
        self.assertIn('source_too_large', explicit['warnings'])
        self.assertFalse(self.client.calls)
        self.assertTrue(self.view()['current_decisions'])
        self.assertEqual(self.client.calls[0][0]['sources'][0]['text'], 'x' * 12001)

    def test_long_context_must_fit_alongside_citation_and_questions(self):
        self.write(self.paths[-1], 'x' * 47000)
        result = self.view()
        self.drain()
        self.assertFalse(result['current_decisions'])
        progress = result['verification']['progress']
        self.assertEqual(progress['state'], 'blocked')
        self.assertEqual(progress['claims'][0]['reason'], 'counterevidence_request_too_large')
        self.assertFalse(self.client.calls)

    def test_short_project_can_require_multiple_complete_batches(self):
        self.paths = self.paths[:3]
        for path in self.paths[1:]:
            self.write(path, 'observation ' * 2000)
        self.assertFalse(self.view()['current_decisions'])
        self.drain(1)
        self.assertFalse(self.view()['current_decisions'])
        self.drain()
        self.assertTrue(self.view()['current_decisions'])
        self.assertEqual(len(self.client.calls), 2)
        for state, _ in self.client.calls:
            self.assertEqual(state['sources'][0]['path'], self.paths[0])

    def test_provider_failure_preserves_progress_and_sets_retry_without_call_storm(self):
        from second_brain_mcp.typesafe_client import TypeSafeError
        self.view(); self.drain(1)
        self.client.fail = TypeSafeError('rate_limit')
        self.drain()
        count = len(self.client.calls)
        self.drain()
        final = self.view()
        self.assertEqual(len(self.client.calls), count)
        self.assertEqual(final['verification']['progress']['completed_batches'], 1)
        self.assertEqual(final['verification']['progress']['state'], 'retry_wait')

    def test_only_one_worker_can_lease_same_project_and_stale_finish_cannot_overwrite(self):
        from second_brain_mcp.project_state_store import ProjectStateStore
        self.view(); store = ProjectStateStore(self.root)
        key, record = store.lease()
        self.assertIsNone(ProjectStateStore(self.root).lease())
        self.write(self.paths[-1], 'New content changes view identity.')
        self.view()
        self.assertFalse(store.finish(key, record, {'status': 'complete'}))
        self.assertIsNotNone(store.lease())

    def test_public_briefing_rebuilds_membership_before_background_processing(self):
        from test_project_briefing import write_page
        write_page(self.root, 'wiki/projects/atlas.md', title='Atlas', page_type='project', scope='atlas')
        for i in range(10):
            write_page(self.root, f'wiki/decisions/choice-{i}.md', title=f'Choice {i}',
                       page_type='decision', scope='atlas', extra='valid_from: 2026-10-01',
                       body=f'Service {i} uses SQLite.\n')
        first = self.vault.project_briefing('atlas', as_of='2026-10-19', limit=2)
        self.assertFalse(first['current_decisions'])
        self.drain()
        final = self.vault.project_briefing('atlas', as_of='2026-10-19', limit=2)
        self.assertEqual(len(final['current_decisions']), 2)

    def test_russian_decision_without_english_claim_pattern_is_verified(self):
        from test_project_briefing import write_page
        write_page(self.root, 'wiki/projects/atlas.md', title='Atlas', page_type='project', scope='atlas')
        statement = 'Для проекта выбран зелёный цвет интерфейса.'
        write_page(self.root, 'wiki/decisions/ru.md', title='Цвет интерфейса', page_type='decision', scope='atlas',
                   extra='valid_from: 2026-10-19', body=statement+'\n')
        result = self.vault.project_briefing('atlas', as_of='2026-10-19')
        self.assertIn(statement, [row['text'] for row in result['current_decisions']])

    def test_decisions_do_not_consume_every_action_verification_slot(self):
        data = self.data([f'Decision {i}' for i in range(6)])
        data['next_actions'] = [dict(text='Deploy the worker.', citation_ids=['c'],
                                     kind='explicit_commitment', effective_at='')]
        result = self.view(data)
        self.assertIn('Deploy the worker.', [claim['text'] for claim in result['verification']['claims']])

    def test_completed_claim_survives_later_claim_provider_exhaustion(self):
        from second_brain_mcp.project_state_store import ProjectStateStore, PREFIX
        from second_brain_mcp.project_catalog import canonical_json
        data = self.data(['Atlas was deployed successfully.', 'Another decision.'])
        self.view(copy.deepcopy(data)); self.drain(4)
        store = ProjectStateStore(self.root)
        with store.store.transaction() as db:
            row = db.execute('SELECT key,value FROM state WHERE key LIKE ?', (PREFIX+'%',)).fetchone()
            import json
            record = json.loads(row['value'])
            record.update(status='blocked', reason='rate_limit')
            db.execute('UPDATE state SET value=? WHERE key=?', (canonical_json(record), row['key']))
        final = self.view(copy.deepcopy(data))
        self.assertEqual([r['text'] for r in final['current_decisions']], ['Atlas was deployed successfully.'])
        self.assertEqual(final['verification']['progress']['claims'][0]['reason'], 'verified')
        self.assertEqual(final['verification']['progress']['claims'][1]['reason'], 'rate_limit')

    def test_oversized_single_claim_does_not_block_another_claim(self):
        from second_brain_mcp.project_state import indexed_verification
        claims = [{'text': 'large'*20000, 'citation_paths': ['wiki/new.md']},
                  {'text': 'Atlas was deployed successfully.', 'citation_paths': ['wiki/new.md']}]
        def read():
            return indexed_verification(self.vault, query='Atlas', as_of='2026-10-19',
                                        claims=claims, paths=self.paths)
        read(); self.drain()
        final = read()
        self.assertFalse(final['claims'][0]['usable'])
        self.assertTrue(final['claims'][1]['usable'])
        self.assertEqual(final['progress']['claims'][0]['reason'], 'claim_context_too_large')

    def test_truncated_cached_task_plan_cannot_promote_partial_coverage(self):
        import json
        from second_brain_mcp.project_state_store import ProjectStateStore, PREFIX
        from second_brain_mcp.project_catalog import canonical_json
        self.view(); self.drain(1)
        store = ProjectStateStore(self.root)
        with store.store.transaction() as db:
            row = db.execute('SELECT key,value FROM state WHERE key LIKE ?', (PREFIX+'%',)).fetchone()
            record = json.loads(row['value'])
            record['tasks'] = [t for t in record['tasks'] if t['result']]
            db.execute('UPDATE state SET value=? WHERE key=?', (canonical_json(record), row['key']))
        self.assertFalse(self.view()['current_decisions'])
