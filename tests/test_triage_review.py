import importlib.util
from datetime import datetime,timezone,timedelta
from triage_test_support import GitVaultTestCase

class ReviewTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.triage_review'),'triage scheduler missing')
        from second_brain_mcp.triage_config import TriageConfig
        from second_brain_mcp.triage_store import TriageStore
        from second_brain_mcp.triage_review import run_retrospective
        object.__setattr__(self.vault,'triage_config',TriageConfig(enabled=True))
        self.store=TriageStore(self.root);self.run=run_retrospective;self.now=datetime.now(timezone.utc)

    def test_overdue_startup_has_one_review_and_elapsed_due_time(self):
        self.store.set_state('next_due_utc',(self.now-timedelta(days=30)).isoformat())
        first=self.run(self.vault,self.store,now=self.now)
        self.assertTrue(first['complete']);self.assertEqual(first['state'],'completed')
        self.assertEqual(datetime.fromisoformat(self.store.get_state('next_due_utc'))-self.now,timedelta(hours=72))
        self.assertEqual(self.run(self.vault,self.store,now=self.now)['state'],'not_due')

    def test_scan_limit_continues_without_claiming_coverage(self):
        from dataclasses import replace
        object.__setattr__(self.vault,'triage_config',replace(self.vault.triage_config,scan_limit=2))
        for i in range(3):self.write('wiki/note'+str(i)+'.md','---\ntitle: Note\nprivacy: personal\ntype: decision\n---\nSQLite.\n')
        self.git('add','wiki');self.git('commit','-qm','notes')
        first=self.run(self.vault,self.store,now=self.now)
        self.assertEqual(first['examined'],2);self.assertFalse(first['complete'])
        second=self.run(self.vault,self.store,now=self.now)
        self.assertTrue(second['complete']);self.assertEqual(len(self.store.jobs()),3)

    def test_lease_prevents_two_active_reviews(self):
        lease=self.store.begin_review(self.now)
        self.assertEqual(self.store.begin_review(self.now)['state'],'busy')
        self.store.complete_review(lease['review_token'],self.now)
        self.assertEqual(self.store.begin_review(self.now)['state'],'not_due')

    def test_dst_crossing_keeps_seventy_two_elapsed_hours(self):
        from zoneinfo import ZoneInfo
        instant=datetime(2026,10,24,12,tzinfo=timezone.utc)
        self.run(self.vault,self.store,now=instant)
        due=datetime.fromisoformat(self.store.get_state('next_due_utc'))
        self.assertEqual(due-instant,timedelta(hours=72))
        self.assertNotEqual(due.astimezone(ZoneInfo('Europe/Paris')).hour,instant.astimezone(ZoneInfo('Europe/Paris')).hour)

    def test_changed_pagination_restarts_and_deduplicates(self):
        from dataclasses import replace
        object.__setattr__(self.vault,'triage_config',replace(self.vault.triage_config,scan_limit=1))
        for name in ('middle','last'):self.write('wiki/'+name+'.md','---\ntitle: '+name+'\ntype: decision\nprivacy: personal\n---\nChoice.\n')
        self.git('add','wiki');self.git('commit','-qm','notes')
        self.assertFalse(self.run(self.vault,self.store,now=self.now)['complete'])
        self.write('wiki/first.md','---\ntitle: First\ntype: decision\nprivacy: personal\n---\nChoice.\n')
        self.git('add','wiki/first.md');self.git('commit','-qm','first')
        for _ in range(4):self.run(self.vault,self.store,now=self.now)
        self.assertEqual({j['path'] for j in self.store.jobs()},{'wiki/first.md','wiki/middle.md','wiki/last.md'})
