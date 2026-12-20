"""Current view identity preserves intraday facts and expires at temporal changes."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import os

from triage_test_support import GitVaultTestCase
from test_read_verification import ChoiceClient
from test_project_briefing import write_page
from second_brain_mcp.project_state import indexed_verification
from second_brain_mcp.project_state_worker import advance
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault


class ProjectStateTimeTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'})
        env.start(); self.addCleanup(env.stop)
        self.client = ChoiceClient()
        self.vault = Vault(self.root, typesafe_client=self.client,
                           triage_config=TriageConfig(enabled=True))
        self.now = datetime.now(timezone.utc)
        self.paths = [f'wiki/context-{i}.md' for i in range(10)]
        for path in self.paths:
            self.write(path, '---\nprivacy: personal\n---\nAtlas uses SQLite.\n')

    def indexed(self, instant, *, as_of=''):
        return indexed_verification(self.vault, query='State of Atlas', as_of=as_of,
            evaluation_as_of=instant.isoformat(), paths=self.paths,
            claims=[{'text': 'Atlas uses SQLite.', 'citation_paths': [self.paths[0]]}])

    def test_intraday_decision_and_since_are_replayed_at_original_instant(self):
        write_page(self.root, 'wiki/projects/atlas.md', title='Atlas', page_type='project', scope='atlas')
        effective = (self.now - timedelta(seconds=10)).isoformat()
        since = (self.now - timedelta(seconds=20)).isoformat()
        for i in range(10):
            write_page(self.root, f'wiki/decisions/choice-{i}.md', title=f'Choice {i}',
                page_type='decision', scope='atlas', extra='valid_from: ' + effective,
                body=f'Service {i} uses SQLite.\n')
        first = self.vault.project_briefing('atlas', since=since, limit=2)
        self.assertFalse(first['current_decisions'])
        advance(self.vault, max_batches=20)
        final = self.vault.project_briefing('atlas', since=since, limit=2)
        self.assertEqual(len(final['current_decisions']), 2)
        self.assertTrue(all(state['requested_as_of'] >= effective for state, _ in self.client.calls))

    def test_current_identity_reuses_progress_until_frontmatter_boundary(self):
        boundary = self.now + timedelta(minutes=10)
        self.write(self.paths[-1], '---\nprivacy: personal\nvalid_from: '+boundary.isoformat()+'\n---\nAtlas uses SQLite.\n')
        first = self.indexed(self.now)
        advance(self.vault, max_batches=20)
        before = self.indexed(self.now + timedelta(minutes=1))
        self.assertEqual(before['status'], 'verified')
        self.assertEqual(before['request_sha256'], first['request_sha256'])
        after = self.indexed(boundary)
        self.assertNotEqual(after['request_sha256'], first['request_sha256'])
        self.assertFalse(after['claims'][0]['usable'])

    def test_structured_claim_boundary_changes_identity_without_file_edit(self):
        boundary = self.now + timedelta(minutes=10)
        self.write(self.paths[-1], '---\nprivacy: personal\n---\n## Structured Claims\n```json\n'
            '[{"subject":"Atlas","relation":"uses","value":"SQLite","valid_until":"'+boundary.isoformat()+'"}]\n```\n')
        first = self.indexed(self.now)
        advance(self.vault, max_batches=20)
        self.assertEqual(self.indexed(self.now + timedelta(minutes=1))['status'], 'verified')
        self.assertNotEqual(self.indexed(boundary)['request_sha256'], first['request_sha256'])

    def test_explicit_historical_instants_never_share_current_identity(self):
        first = self.indexed(self.now, as_of=self.now.isoformat())
        second = self.indexed(self.now + timedelta(seconds=1), as_of=(self.now + timedelta(seconds=1)).isoformat())
        current = self.indexed(self.now)
        self.assertNotEqual(first['request_sha256'], second['request_sha256'])
        self.assertNotEqual(first['request_sha256'], current['request_sha256'])

    def test_resume_reuses_pinned_instant_and_worker_stops_at_time_boundary(self):
        from second_brain_mcp.project_state_store import ProjectStateStore
        boundary = self.now + timedelta(minutes=10)
        self.write(self.paths[-1], '---\nprivacy: personal\nvalid_until: '+boundary.isoformat()+'\n---\nAtlas uses SQLite.\n')
        self.indexed(self.now)
        advance(self.vault, max_batches=1)
        self.indexed(self.now + timedelta(minutes=1))
        advance(self.vault, max_batches=1)
        self.assertEqual(len({state['requested_as_of'] for state, _ in self.client.calls}), 1)
        count = len(self.client.calls)
        with patch('second_brain_mcp.project_state_store.time.time', return_value=boundary.timestamp()):
            self.assertIsNone(ProjectStateStore(self.root).lease())
            self.assertEqual(advance(self.vault, max_batches=20)['processed'], 0)
        self.assertEqual(len(self.client.calls), count)

    def test_midnight_changes_current_identity_without_metadata_boundary(self):
        midnight = (self.now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        first = self.indexed(self.now)
        second = self.indexed(midnight)
        self.assertNotEqual(first['request_sha256'], second['request_sha256'])

    def test_lease_takeover_rejects_original_worker_result(self):
        from second_brain_mcp.project_state_store import ProjectStateStore
        store = ProjectStateStore(self.root)
        self.indexed(self.now)
        key, original = store.lease()
        with patch('second_brain_mcp.project_state_store.time.time', return_value=original['lease_until'] + 1):
            replacement_key, replacement = store.lease()
            self.assertEqual(replacement_key, key)
            self.assertFalse(store.finish(key, original, {'status': 'complete'}))
            self.assertTrue(store.finish(key, replacement, {'status': 'complete'}))

    def test_prose_absolute_deadline_invalidates_without_metadata_or_structured_claim(self):
        boundary = self.now + timedelta(minutes=10)
        self.write(self.paths[-1], 'Atlas uses SQLite only until '+boundary.isoformat()+
                   '. After this instant the current store is PostgreSQL.\n')
        first = self.indexed(self.now)
        advance(self.vault, max_batches=20)
        self.assertTrue(self.indexed(self.now + timedelta(minutes=1))['claims'][0]['usable'])
        after = self.indexed(boundary + timedelta(seconds=1))
        self.assertFalse(after['claims'][0]['usable'])
        self.assertNotEqual(after['request_sha256'], first['request_sha256'])

    def test_prose_boundary_normalizes_offsets_and_common_named_date(self):
        from second_brain_mcp.project_state_time import current_window
        instant = datetime(2030, 10, 19, 11, 0, tzinfo=timezone.utc)
        texts = ['Changed at 2030-10-19T15:00:00+03:00.',
                 'Changed on October 19, 2030 at 12:00 UTC.',
                 'Changed on 19 October 2030 at 12:00Z.',
                 'Changed on 2030-10-19 at 12:00 UTC.',
                 'Changed on October 19, 2030 at 12:00 PM UTC.',
                 'Changed on 2030-10-19T15:00+03.',
                 'Changed on October 19, 2030 at 15:00 UTC+03:00.']
        for text in texts:
            with self.subTest(text=text):
                document = {'path': 'wiki/state.md', 'metadata': {}, 'text': text}
                window, expiry = current_window([document], instant)
                self.assertEqual(expiry, datetime(2030, 10, 19, 12, 0, tzinfo=timezone.utc).timestamp())
                changed, _ = current_window([document], instant + timedelta(hours=1))
                self.assertNotEqual(window, changed)
