"""Completed verification survives daily capture without certifying changed evidence."""
from datetime import datetime, timedelta, timezone
import os
from unittest.mock import patch

from triage_test_support import GitVaultTestCase
from test_read_verification import ChoiceClient
from second_brain_mcp.project_state import indexed_verification
from second_brain_mcp.project_state_store import ProjectStateStore
from second_brain_mcp.project_state_worker import advance
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault


class ProjectStateReuseTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'})
        env.start(); self.addCleanup(env.stop)
        self.client = ChoiceClient()
        self.vault = Vault(self.root, typesafe_client=self.client,
            triage_config=TriageConfig(enabled=True, credential_fingerprint='test'))
        self.now = datetime.now(timezone.utc)
        self.paths = [f'wiki/context-{i}.md' for i in range(20)]
        for path in self.paths:
            self.write(path, '---\nprivacy: personal\n---\nAtlas uses SQLite.\n')
        self.claims = [{'text': 'Atlas uses SQLite.', 'citation_paths': [self.paths[0]]}]

    def view(self, *, instant=None, as_of='', **kwargs):
        return indexed_verification(self.vault, query='State of Atlas', as_of=as_of,
            evaluation_as_of=(instant or self.now).isoformat(), paths=self.paths,
            claims=self.claims, **kwargs)

    def add(self, text='Unrelated daily note.'):
        path = 'wiki/daily.md'
        self.write(path, '---\nprivacy: personal\ncreated: '+self.now.isoformat()+'\n---\n'+text)
        self.paths.insert(1, path)  # Insertion must not reshuffle completed batches.
        return path

    def test_addition_preserves_completed_work_but_withholds_until_new_evidence_checked(self):
        self.view(); advance(self.vault, max_batches=2)
        self.assertEqual(len(self.client.calls), 2)
        added = self.add()
        pending = self.view(instant=self.now + timedelta(seconds=1))
        self.assertEqual(pending['progress']['completed_batches'], 2)
        self.assertFalse(pending['claims'][0]['usable'])
        advance(self.vault, max_batches=20)
        self.assertTrue(self.view(instant=self.now + timedelta(seconds=2))['claims'][0]['usable'])
        self.assertEqual(len(self.client.calls), 3)
        self.assertIn(added, [d['path'] for d in self.client.calls[-1][0]['sources']])

    def test_counterevidence_edit_rechecks_only_affected_batch(self):
        self.view(); advance(self.vault, max_batches=20)
        self.write(self.paths[-1], 'Atlas now also has a search index.')
        pending = self.view()
        self.assertEqual(pending['progress']['completed_batches'], 2)
        self.assertFalse(pending['claims'][0]['usable'])
        advance(self.vault, max_batches=20)
        self.assertTrue(self.view()['claims'][0]['usable'])
        self.assertEqual(len(self.client.calls), 4)

    def test_changed_positive_source_invalidates_every_batch(self):
        self.view(); advance(self.vault, max_batches=20)
        self.write(self.paths[0], 'Atlas previously used SQLite.')
        self.assertEqual(self.view()['progress']['completed_batches'], 0)

    def test_uncertain_judgment_is_not_resampled_after_new_note(self):
        original = self.client.evaluate
        def evaluate(state, questions):
            result = original(state, questions)
            result['answers']['claim_0']['confidence'] = .94
            return result
        self.client.evaluate = evaluate
        self.view(); advance(self.vault, max_batches=20)
        self.add(); pending = self.view()
        self.assertEqual(pending['progress']['claims'][0]['reason'], 'claim_support_uncertain')
        advance(self.vault, max_batches=20)
        self.assertEqual(len(self.client.calls), 1)
        self.assertFalse(self.view()['claims'][0]['usable'])

    def test_late_contradiction_rejects_previously_complete_claim(self):
        self.view(); advance(self.vault, max_batches=20)
        added = self.add('Atlas no longer uses SQLite.')
        original = self.client.evaluate
        def evaluate(state, questions):
            result = original(state, questions)
            if added in [d['path'] for d in state['sources']]:
                answer = result['answers']['claim_0']
                answer.update(choice='contradicted', probabilities={
                    choice: float(choice == 'contradicted') for choice in answer['probabilities']})
            return result
        self.client.evaluate = evaluate
        pending = self.view()
        self.assertEqual(pending['progress']['completed_batches'], 3)
        self.assertFalse(pending['claims'][0]['usable'])
        advance(self.vault, max_batches=20)
        final = self.view()
        self.assertEqual(final['claims'][0]['judgment'], 'contradicted')
        self.assertFalse(final['claims'][0]['usable'])
        self.assertEqual(len(self.client.calls), 4)

    def test_claim_reorder_preserves_matching_results_and_not_new_claims(self):
        self.claims.append({'text': 'Atlas also uses FTS.', 'citation_paths': [self.paths[0]]})
        self.view(); advance(self.vault, max_batches=4)
        self.claims.reverse()
        result = self.view()
        self.assertFalse(result['claims'][0]['usable'])
        self.assertTrue(result['claims'][1]['usable'])
        advance(self.vault, max_batches=20)
        self.assertEqual(len(self.client.calls), 6)
        self.claims[0]['text'] = 'Atlas uses another index.'
        result = self.view()
        self.assertFalse(result['claims'][0]['usable'])
        self.assertTrue(result['claims'][1]['usable'])

    def test_removal_never_reuses_batch_containing_removed_source(self):
        self.view(); advance(self.vault, max_batches=20)
        self.paths.pop()
        result = self.view()
        self.assertEqual(result['progress']['completed_batches'], 2)
        self.assertFalse(result['claims'][0]['usable'])
        advance(self.vault, max_batches=20)
        self.assertTrue(self.view()['claims'][0]['usable'])
        self.assertEqual(len(self.client.calls), 4)

    def test_new_private_source_blocks_entire_plan_without_provider_calls(self):
        self.view(); advance(self.vault, max_batches=20)
        added = self.add()
        self.write(added, '---\nprivacy: sensitive\n---\nPrivate correction.')
        result = self.view()
        self.assertFalse(result['claims'][0]['usable'])
        self.assertEqual(result['progress']['state'], 'blocked')
        advance(self.vault, max_batches=20)
        self.assertEqual(len(self.client.calls), 3)

    def test_batch_time_boundary_prevents_reusing_earlier_support(self):
        boundary = self.now + timedelta(seconds=5)
        self.write(self.paths[-1], 'Atlas uses SQLite until '+boundary.isoformat()+'.')
        self.view(); advance(self.vault, max_batches=20)
        result = self.view(instant=boundary + timedelta(seconds=1))
        self.assertFalse(result['claims'][0]['usable'])
        self.assertEqual(result['progress']['completed_batches'], 2)

    def test_credential_change_and_day_boundary_invalidate_all_reuse(self):
        self.view(); advance(self.vault, max_batches=20)
        self.vault = Vault(self.root, typesafe_client=self.client,
            triage_config=TriageConfig(enabled=True, credential_fingerprint='other'))
        self.assertEqual(self.view()['progress']['completed_batches'], 0)
        advance(self.vault, max_batches=20)
        self.assertEqual(self.view(instant=self.now + timedelta(days=1))['progress']['completed_batches'], 0)

    def test_historical_views_do_not_share_instants(self):
        self.view(as_of=self.now.isoformat()); advance(self.vault, max_batches=20)
        self.add()
        self.assertEqual(self.view(as_of=self.now.isoformat())['progress']['completed_batches'], 3)
        later = self.now + timedelta(seconds=1)
        self.assertEqual(self.view(as_of=later.isoformat(), instant=later)['progress']['completed_batches'], 0)

    def test_source_churn_preserves_provider_backoff(self):
        from second_brain_mcp.typesafe_client import TypeSafeError
        self.view(); advance(self.vault, max_batches=1)
        self.client.fail = TypeSafeError('rate_limit')
        advance(self.vault, max_batches=1)
        self.add()
        result = self.view()
        self.assertEqual(result['progress']['completed_batches'], 1)
        self.assertEqual(result['progress']['state'], 'retry_wait')
        calls = len(self.client.calls)
        self.client.fail = None
        advance(self.vault, max_batches=20)
        self.assertEqual(len(self.client.calls), calls)

    def test_reuse_does_not_extend_original_result_lifetime(self):
        self.view(); advance(self.vault, max_batches=20)
        store = ProjectStateStore(self.root)
        with store.store.connection() as db:
            import json
            before = json.loads(db.execute('SELECT value FROM state WHERE key GLOB ?', ('project_state:*',)).fetchone()[0])
        self.add(); self.view()
        with store.store.connection() as db:
            after = json.loads(db.execute('SELECT value FROM state WHERE key GLOB ?', ('project_state:*',)).fetchone()[0])
        self.assertLessEqual(after['expires'], before['expires'])
        with patch('second_brain_mcp.project_state_store.time.time', return_value=before['expires'] + 1):
            self.assertEqual(self.view()['progress']['completed_batches'], 0)

    def test_worker_replans_changed_project_without_waiting_for_another_reader(self):
        from test_project_briefing import write_page
        write_page(self.root, 'wiki/projects/atlas.md', title='Atlas', page_type='project', scope='atlas')
        for i in range(12):
            write_page(self.root, f'wiki/decisions/choice-{i}.md', title=f'Choice {i}',
                page_type='decision', scope='atlas', body=f'Service {i} uses SQLite.\n')
        self.vault.project_briefing('atlas', limit=2)
        advance(self.vault, max_batches=1)
        original_batch = self.client.calls[0][0]
        write_page(self.root, 'wiki/logs/new.md', title='New activity', page_type='log',
            scope='atlas', body='A daily progress note.\n')
        advance(self.vault, max_batches=20)
        result = self.vault.project_briefing('atlas', limit=2)
        self.assertEqual(len(result['current_decisions']), 2)
        self.assertEqual(sum(state['sources'] == original_batch['sources']
            and state['claims'] == original_batch['claims'] for state, _ in self.client.calls), 1)

    def test_worker_does_not_send_queued_scope_through_changed_credentials(self):
        self.view()
        self.vault = Vault(self.root, typesafe_client=self.client,
            triage_config=TriageConfig(enabled=True, credential_fingerprint='changed'))
        self.assertEqual(advance(self.vault, max_batches=20)['processed'], 0)
        self.assertEqual(self.client.calls, [])

    def test_corrupt_or_missing_time_provenance_cannot_reuse_results(self):
        import copy
        import json
        self.view(); advance(self.vault, max_batches=20)
        store = ProjectStateStore(self.root)
        with store.store.connection() as db:
            row = db.execute('SELECT key,value FROM state WHERE key GLOB ?', ('project_state:*',)).fetchone()
            key, healthy = row[0], json.loads(row[1])
        variants = []
        for name, value in [('checked_as_of', None), ('checked_as_of', 'yesterday'),
                            ('result_expires', 'never'), ('result_expires', healthy['expires'] - 1)]:
            broken = copy.deepcopy(healthy)
            broken['tasks'][0][name] = value
            variants.append(broken)
        broken = copy.deepcopy(healthy); del broken['tasks'][0]['checked_as_of']; variants.append(broken)
        broken = copy.deepcopy(healthy); broken['reuse_identity'] = None; variants.append(broken)
        for broken in variants:
            with self.subTest(variant=variants.index(broken)):
                store.store.set_state(key, broken)
                self.assertEqual(self.view()['progress']['completed_batches'], 0)

    def test_changed_scope_does_not_accept_old_worker_completion(self):
        self.view(); advance(self.vault, max_batches=1)
        store = ProjectStateStore(self.root)
        key, old = store.lease()
        self.add(); result = self.view()
        self.assertEqual(result['progress']['completed_batches'], 1)
        self.assertFalse(store.finish(key, old, {'status': 'complete'}))

    def test_large_project_completes_despite_daily_notes_between_worker_runs(self):
        for i in range(20, 224):
            path = f'wiki/context-{i}.md'
            self.write(path, '---\nprivacy: personal\n---\nAtlas background context.\n')
            self.paths.append(path)
        self.view()
        for run in range(5):
            advance(self.vault, max_batches=8)
            if run < 4:
                path = f'wiki/daily-{run}.md'
                self.write(path, '---\nprivacy: personal\n---\nA daily progress note.\n')
                self.paths.insert(1, path)
                result = self.view()
                self.assertEqual(result['progress']['completed_batches'], 8 * (run + 1))
                self.assertFalse(result['claims'][0]['usable'])
        result = self.view()
        self.assertTrue(result['claims'][0]['usable'])
        self.assertEqual(result['coverage']['examined_sources'], 228)
        self.assertEqual(len(self.client.calls), 33)
