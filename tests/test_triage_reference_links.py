"""Explicit comparison references retain existing evidence safety gates."""
import json
from datetime import datetime, timezone
from triage_test_support import GitVaultTestCase
from test_triage_policy import ChoiceFixture
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.triage_inbox_resolution import assess_inbox_review


class ReferenceLinkTests(GitVaultTestCase):
    def assess(self, path, client):
        provenance=json.dumps({'sources':[path]})
        review=self.vault.append_review('Different earlier title',
            'Capture draft:\n- Provenance JSON: '+provenance+'\nEarlier state.')
        result=assess_inbox_review(self.vault,TriageStore(self.root),client,
            review['review_id'],now=datetime.now(timezone.utc),apply=False)
        self.assertIn(review['review_id'],(self.root/'reviews/inbox.md').read_text())
        return result

    def test_explicit_canonical_reference_reaches_assessment_without_resolving(self):
        saved=self.vault.save_memory(title='Later record',content='Same task was handled.')
        client=ChoiceFixture(relationship='historical_record')
        result=self.assess(saved['path'],client)
        self.assertEqual(result['status'],'ready')
        self.assertEqual(result['evidence_paths'],[saved['path']])
        self.assertEqual(client.calls,1)

    def test_external_reference_is_not_canonical_comparison(self):
        saved=self.vault.ingest_source(title='External claim',content='Unverified external text.')
        client=ChoiceFixture(relationship='historical_record')
        result=self.assess(saved['summary_path'],client)
        self.assertEqual(result['status'],'incomplete')
        self.assertEqual(client.calls,0)

    def test_sensitive_reference_is_not_disclosed(self):
        saved=self.vault.save_memory(title='Sensitive record',content='Private details.',privacy='sensitive')
        client=ChoiceFixture(relationship='historical_record')
        result=self.assess(saved['path'],client)
        self.assertEqual(result['status'],'excluded')
        self.assertEqual(client.calls,0)

    def test_missing_reference_does_not_establish_evidence(self):
        client=ChoiceFixture(relationship='historical_record')
        result=self.assess('wiki/missing.md',client)
        self.assertEqual(result['status'],'insufficient')
        self.assertEqual(client.calls,0)
