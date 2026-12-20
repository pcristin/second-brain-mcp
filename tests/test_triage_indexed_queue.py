"""Historical payloads cannot dominate a small foreground queue operation."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain_mcp.triage_store import TriageStore


class IndexedTriageQueueTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = TriageStore(self.root)
        self.now = datetime(2026, 11, 1, tzinfo=timezone.utc)

    def insert(self, db, jid, state, path='wiki/x.md', review=None, lane='fresh', created=1,
               not_before=0, lease_until=0, reason=''):
        data = {'path': path, 'reason': reason, 'attempt_count': 0}
        if review is not None:
            data['review_id'] = review
        db.execute('INSERT INTO jobs(job_id,data,state,lane,created,not_before,lease_until) VALUES(?,?,?,?,?,?,?)',
                   (jid, json.dumps(data), state, lane, created, not_before, lease_until))

    def test_existing_version_one_ledger_keeps_legacy_writes_and_review_identities(self):
        with self.store.transaction() as db:
            names = [row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='index' AND name LIKE 'triage_%_v1'")]
            for name in names:
                db.execute(f'DROP INDEX {name}')
            for jid, state, rid in [('new', 'awaiting_commit', 'a'), ('same', 'pending_review', 'a'),
                                    ('different', 'retry', 'b'), ('missing', 'suspended', None),
                                    ('running', 'running', 'a')]:
                self.insert(db, jid, state, path='reviews/inbox.md', review=rid)
                db.execute("INSERT INTO proposals VALUES(?,?,?,1)", (jid, jid, '{}'))
        store = TriageStore(self.root)
        with store.transaction() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 1)
            # A pre-upgrade writer can continue using the original table layout.
            self.insert(db, 'late', 'ready', path='reviews/inbox.md', review='a')
        store.activate('new', 'commit')
        self.assertEqual({j['job_id'] for j in store.jobs(['invalidated'])}, {'same','late'})
        self.assertEqual({j['job_id'] for j in store.jobs(['running','retry','suspended'])},
                         {'running','different','missing'})
        with store.connection() as db:
            self.assertEqual([r[0] for r in db.execute('SELECT proposal_id FROM proposals WHERE active=0')], ['same'])

    def test_wiki_activation_ignores_review_selector_and_filtered_listing_is_ordered(self):
        with self.store.transaction() as db:
            self.insert(db, 'new', 'awaiting_commit', review='b', created=2)
            self.insert(db, 'z', 'retry', review='a', created=1)
            self.insert(db, 'b', 'ready', review='c', created=1)
            self.insert(db, 'other', 'ready', path="wiki/a' OR 1=1 --.md")
        self.store.activate('new', 'commit')
        self.assertEqual([j['job_id'] for j in self.store.jobs(('invalidated','ready'), path='wiki/x.md')],
                         ['b','z','new'])
        self.assertEqual([j['job_id'] for j in self.store.jobs(path="wiki/a' OR 1=1 --.md")], ['other'])
        self.assertEqual(self.store.jobs([]), [])

    def test_historical_jobs_are_outside_foreground_statement_budgets(self):
        with self.store.transaction() as db:
            for i in range(1800):
                self.insert(db, str(i), 'pending_review', path=f'wiki/historical-{i}.md')
            self.insert(db, 'active', 'running', lease_until=self.now.timestamp()+120)
            self.insert(db, 'expired', 'running', lane='backlog', lease_until=self.now.timestamp())
            self.insert(db, 'future', 'deferred', not_before=self.now.timestamp()+100)
            self.insert(db, 'next', 'awaiting_commit', path='wiki/new.md')
        connection = self.store.connection
        @contextmanager
        def bounded():
            with connection() as db:
                # Abort a foreground statement that walks the historical table.
                db.set_progress_handler(lambda: 1, 1000)
                yield db
        with patch.object(self.store, 'connection', bounded):
            self.assertEqual([j['job_id'] for j in self.store.jobs(['awaiting_commit'])], ['next'])
            self.store.activate('next', 'commit')
            fresh = self.store.lease(now=self.now, worker_id='w', lane='fresh', limit=4)
            backlog = self.store.lease(now=self.now, worker_id='w', lane='backlog', limit=4)
        self.assertEqual([j['job_id'] for j in fresh], ['next'])
        self.assertEqual([j['job_id'] for j in backlog], ['expired'])

    def test_failures_aggregate_across_states_without_counting_finished_work(self):
        with self.store.transaction() as db:
            for jid, state, reason in [('a','pending_review','provider_transient'), ('b','retry','provider_transient'),
                                       ('c','suspended','auth'), ('d','deferred','budget'),
                                       ('e','completed','provider_transient')]:
                self.insert(db, jid, state, reason=reason)
        self.assertEqual(self.store.status()['operational_failures'], {'provider_transient':2,'auth':1})
