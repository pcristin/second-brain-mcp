"""Apply validation and receipt reconciliation need only the selected proposals."""
import unittest
from unittest.mock import patch


class TriageApplyLookupTests(unittest.TestCase):
    def test_apply_does_not_decode_unrelated_history(self):
        from test_triage_apply import ApplyTests
        case = ApplyTests('test_category_and_membership_apply_in_one_operation')
        self.addCleanup(case.doCleanups)
        case.setUp()
        # A historical row outside every selected job/path/review must not
        # affect a new commit or its receipt.
        with case.store.transaction() as db:
            db.execute('INSERT INTO proposals VALUES(?,?,?,?)', ('archived', 'unrelated', '{invalid', 0))
        self.assertTrue(case.apply()['commit']['committed'])
        self.assertFalse(any(p['active'] for p in case.store.get_proposals(case.ids)))

    def test_validation_uses_the_catalog_from_the_actual_evidence_bundle(self):
        from test_triage_apply import ApplyTests
        from second_brain_mcp import triage_snapshot, triage_apply
        case = ApplyTests('test_category_and_membership_apply_in_one_operation')
        self.addCleanup(case.doCleanups)
        case.setUp()
        with patch.object(triage_snapshot, 'wiki_metadata', wraps=triage_snapshot.wiki_metadata) as snapshots:
            triage_apply._check(case.vault, case.store.get_proposals(case.ids)[0], case.store, 'automatic', '')
        self.assertEqual(snapshots.call_count, 1)
