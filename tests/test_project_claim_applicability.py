"""Persist scoped applicability without weakening derived-record integrity."""
import copy
import json
import unittest

import test_project_state as support
from test_claim_citation_applicability import ScopedClient
from second_brain_mcp.vault import Vault
from second_brain_mcp.project_state_store import ProjectStateStore, PREFIX
from second_brain_mcp.project_catalog import canonical_json


class ProjectApplicabilityTests(unittest.TestCase):
    def setUp(self):
        self.fixture = support.ProjectStateTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.client = ScopedClient()
        self.fixture.vault = Vault(self.fixture.root, typesafe_client=self.client,
                                   triage_config=self.fixture.vault.triage_config)

    def test_scoped_claim_survives_full_counterevidence_and_restart(self):
        f = self.fixture
        f.view(); f.drain()
        final = f.view()
        self.assertEqual(len(final['current_decisions']), 1)
        self.assertTrue(final['verification']['coverage']['complete'])
        self.assertEqual(final['verification']['claims'][0]['citation_applicability']['judgment'], 'relevant')
        self.assertTrue(all(not s['usable'] for s in final['verification']['sources']))
        count = len(self.client.calls)
        f.vault = Vault(f.root, typesafe_client=self.client, triage_config=f.vault.triage_config)
        self.assertTrue(f.view()['current_decisions'])
        self.assertEqual(len(self.client.calls), count)

    def test_missing_or_forged_applicability_is_discarded(self):
        f = self.fixture
        f.view(); f.drain()
        self.assertTrue(f.view()['current_decisions'])
        store = ProjectStateStore(f.root)
        with store.store.connection() as db:
            row = db.execute('SELECT key,value FROM state WHERE key LIKE ?', (PREFIX+'%',)).fetchone()
            key, healthy = row['key'], json.loads(row['value'])
        variants = []
        missing = copy.deepcopy(healthy)
        missing['tasks'][0]['result']['claims'][0].pop('citation_applicability')
        variants.append(missing)
        for field, value in [('confidence', .59), ('selected_probability', .59),
                             ('judgment', 'historical'), ('usable', False)]:
            broken = copy.deepcopy(healthy)
            broken['tasks'][0]['result']['claims'][0]['citation_applicability'][field] = value
            variants.append(broken)
        for broken in variants:
            with store.store.transaction() as db:
                db.execute('UPDATE state SET value=? WHERE key=?', (canonical_json(broken), key))
            self.assertFalse(f.view()['current_decisions'])

    def test_uncertain_citation_has_specific_reason_and_stops_only_that_claim(self):
        f = self.fixture
        self.client.citation_choice = 'unclear'
        f.view(); f.drain()
        result = f.view()
        self.assertFalse(result['current_decisions'])
        self.assertEqual(result['verification']['progress']['claims'][0]['reason'], 'claim_citation_uncertain')
        self.assertEqual(len(self.client.calls), 1)
