"""Queue completion must not imply factual or external-work completion."""
import tempfile
import unittest
from pathlib import Path

from jsonschema import validate
from second_brain_mcp.vault import Vault
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.tool_contracts_triage import TRIAGE_OUTPUT_SCHEMAS


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'reviews').mkdir()
        self.inbox = self.root / 'reviews/inbox.md'
        self.inbox.write_text(
            '# Inbox\n\n## Follow up elsewhere\n- Review ID: aaaaaaaaaaaaaaaa\n'
            '- Status: unresolved\n- Context: A report mentions unfinished external work.\n\n'
            '## Administrative closure\n- Review ID: bbbbbbbbbbbbbbbb\n'
            '- Status: resolved\n- Context: Source claim remains unverified.\n')

    def test_empty_queue_does_not_hide_unresolved_inbox_or_certify_claims(self):
        for ledger in (False, True):
            with self.subTest(ledger=ledger):
                if ledger:
                    TriageStore(self.root)
                before = self.inbox.read_bytes()
                result = Vault(self.root).triage_status()
                self.assertEqual(result['pending_verification'], 0)
                inventory = result['review_inventory']
                self.assertEqual(inventory['unresolved_inbox_entries'], 1)
                self.assertEqual(inventory['unresolved_without_pending_job'], 1)
                self.assertEqual(inventory['resolved_inbox_entries'], 1)
                self.assertIsNone(inventory['unverified_claims'])
                self.assertFalse(inventory['external_work_authorization_assessed'])
                self.assertEqual(self.inbox.read_bytes(), before)
                validate(result, TRIAGE_OUTPUT_SCHEMAS['triage_status'])
                if not ledger:
                    self.assertFalse((self.root / '.second-brain-state').exists())

    def test_missing_inbox_is_distinct_from_verified_memory(self):
        self.inbox.unlink()
        inventory = Vault(self.root).triage_status()['review_inventory']
        self.assertEqual(inventory['unresolved_inbox_entries'], 0)
        self.assertIsNone(inventory['unverified_claims'])
        self.assertEqual(inventory['claim_inventory_status'], 'not_measured')

    def test_pending_job_link_does_not_double_count_inbox(self):
        store = TriageStore(self.root)
        # Two jobs referencing one review still represent one inbox entry.
        import json
        # Seed durable job states, independent of the classification worker.
        for index in range(2):
            with store.transaction() as db:
                db.execute("INSERT INTO jobs(job_id,state,created,lane,data) VALUES(?,?,?,?,?)",
                           (str(index)*64, 'pending_review', 1, 'interactive',
                            json.dumps({'review_id': 'aaaaaaaaaaaaaaaa'})))
        result = Vault(self.root).triage_status()
        self.assertEqual(result['pending_verification'], 2)
        self.assertEqual(result['review_inventory']['unresolved_with_pending_job'], 1)
        self.assertEqual(result['review_inventory']['unresolved_without_pending_job'], 0)
