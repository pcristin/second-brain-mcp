"""Damaged derived state is disposable and cannot certify incomplete evidence."""
import copy
import json
import unittest

import test_project_state as support
from second_brain_mcp.project_catalog import canonical_json
from second_brain_mcp.project_state_store import ProjectStateStore, PREFIX


class CorruptionTests(unittest.TestCase):
    def setUp(self):
        fixture = support.ProjectStateTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        self.view = fixture.view
        self.drain = fixture.drain
    def test_worker_discards_malformed_sibling_rows_and_continues(self):
        self.view()
        store=ProjectStateStore(self.root)
        with store.store.transaction() as db:
            for suffix,raw in [('null','null'),('list','[]'),('syntax','{broken'),('shape','{}')]:
                db.execute('INSERT INTO state(key,value) VALUES(?,?)',(PREFIX+suffix,raw))
        store.store.set_state('projectXstate:other_namespace', None)
        self.drain()
        self.assertTrue(self.view()['current_decisions'])
        with store.store.connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM state WHERE key GLOB ?',(PREFIX+'*',)).fetchone()[0],1)
            self.assertIsNotNone(db.execute('SELECT key FROM state WHERE key=?',('projectXstate:other_namespace',)).fetchone())
        self.assertFalse((self.root/'reviews/inbox.md').exists())

    def test_read_replaces_malformed_matching_record(self):
        self.view(); store=ProjectStateStore(self.root)
        with store.store.transaction() as db:
            key=db.execute('SELECT key FROM state WHERE key LIKE ?',(PREFIX+'%',)).fetchone()[0]
            db.execute('UPDATE state SET value=? WHERE key=?',('null',key))
        result=self.view()
        self.assertFalse(result['current_decisions'])
        self.drain()
        self.assertTrue(self.view()['current_decisions'])

    def test_corrupt_results_and_incomplete_plans_never_remain_usable(self):
        self.view(); self.drain(); store=ProjectStateStore(self.root)
        with store.store.connection() as db:
            row=db.execute('SELECT key,value FROM state WHERE key LIKE ?',(PREFIX+'%',)).fetchone()
            key=row['key']; healthy=json.loads(row['value'])
        variants=[]
        broken=copy.deepcopy(healthy);broken['tasks'][0]['result']['claims']=[];variants.append(broken)
        broken=copy.deepcopy(healthy);broken['tasks'][0]['result']['claims'][0]['confidence']='high';variants.append(broken)
        broken=copy.deepcopy(healthy);broken['tasks'][0]['result']['sources'].pop();variants.append(broken)
        broken=copy.deepcopy(healthy);broken['tasks'][0]['result']['claims'][0]['text']='Different claim';variants.append(broken)
        broken=copy.deepcopy(healthy);broken['tasks'][0]['result']['claims'][0].update(judgment='contradicted',usable=True);variants.append(broken)
        broken=copy.deepcopy(healthy);broken['tasks']=broken['tasks'][:1];variants.append(broken)
        broken=copy.deepcopy(healthy);broken['expires']='never';variants.append(broken)
        broken=copy.deepcopy(healthy);broken['updated']=None;variants.append(broken)
        for broken in variants:
            with self.subTest(broken=variants.index(broken)):
                with store.store.transaction() as db:
                    db.execute('UPDATE state SET value=? WHERE key=?',(canonical_json(broken),key))
                self.assertFalse(self.view()['current_decisions'])
        self.assertEqual((self.root/'wiki/new.md').read_text(),'---\nprivacy: personal\n---\nAtlas was deployed successfully.\n')

    def test_finish_cannot_restore_corrupt_record(self):
        self.view();store=ProjectStateStore(self.root)
        key,record=store.lease()
        with store.store.transaction() as db:
            db.execute('UPDATE state SET value=? WHERE key=?',('[]',key))
        self.assertFalse(store.finish(key,record,{'status':'complete'}))
        self.assertIsNone(store.store.get_state(key))
