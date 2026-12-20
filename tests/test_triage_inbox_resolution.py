from datetime import datetime, timezone
from triage_test_support import GitVaultTestCase
from test_triage_policy import ChoiceFixture
from second_brain_mcp.triage_store import TriageStore


class InboxResolutionTests(GitVaultTestCase):
    def test_uncommitted_evidence_is_not_disclosed(self):
        from second_brain_mcp.triage_inbox_resolution import assess_inbox_review
        saved=self.vault.ingest_source(title='Retained article',content='External article body.')
        path=self.root/saved['summary_path'];path.write_bytes(path.read_bytes()+b'Local unsaved edit.\n')
        client=ChoiceFixture(relationship='retained_source')
        result=assess_inbox_review(self.vault,TriageStore(self.root),client,saved['review']['review_id'],now=datetime.now(timezone.utc),apply=True)
        self.assertEqual(result['status'],'uncommitted')
        self.assertEqual(client.calls,0)

    def test_changed_snapshot_cannot_disclose_newly_sensitive_evidence(self):
        from unittest.mock import patch
        from second_brain_mcp import triage_inbox_resolution as module
        uri='https://github.com/example/project/pull/42'
        saved=self.vault.save_memory(title='Published review',content='Published.',source_uri=uri)
        review=self.vault.append_review('Earlier handoff','Capture draft:\n- Provenance JSON: {"source_uri": "'+uri+'"}\nUnpublished.')
        read_metadata=module.wiki_metadata;path=self.root/saved['path']
        def changed_snapshot(root):
            snapshot=read_metadata(root)
            path.write_text(path.read_text().replace('privacy: personal','privacy: sensitive'))
            self.git('add',saved['path']);self.git('commit','-qm','privacy changed')
            return snapshot
        client=ChoiceFixture(relationship='historical_record')
        with patch.object(module,'wiki_metadata',side_effect=changed_snapshot):
            result=module.assess_inbox_review(self.vault,TriageStore(self.root),client,review['review_id'],now=datetime.now(timezone.utc),apply=True)
        self.assertEqual(result['status'],'stale')
        self.assertEqual(client.calls,0)

    def test_missing_review_is_stale_without_a_provider_call(self):
        from second_brain_mcp.triage_inbox_resolution import assess_inbox_review
        client=ChoiceFixture(relationship='historical_record')
        result=assess_inbox_review(self.vault,TriageStore(self.root),client,'a'*16,now=datetime.now(timezone.utc),apply=True)
        self.assertEqual(result['status'],'stale')
        self.assertEqual(client.calls,0)

    def test_owner_resolution_during_jev_call_is_not_overwritten(self):
        from second_brain_mcp.triage_inbox_resolution import assess_inbox_review
        saved=self.vault.ingest_source(title='Retained article',content='External article body.')
        review=saved['review'];vault=self.vault
        class Resolve(ChoiceFixture):
            def evaluate(self,state,questions):
                result=super().evaluate(state,questions)
                vault.resolve_review(title='Retained article',review_id=review['review_id'],resolution='Owner handled this.')
                return result
        result=assess_inbox_review(vault,TriageStore(self.root),Resolve(relationship='retained_source'),review['review_id'],now=datetime.now(timezone.utc),apply=True)
        self.assertEqual(result['status'],'stale')
        self.assertIn('Owner handled this.',(self.root/'reviews/resolved.md').read_text())

    def test_deleted_evidence_during_jev_call_is_stale(self):
        from second_brain_mcp.triage_inbox_resolution import assess_inbox_review
        saved=self.vault.ingest_source(title='Retained article',content='External article body.')
        path=self.root/saved['summary_path']
        class Delete(ChoiceFixture):
            def evaluate(self,state,questions):
                result=super().evaluate(state,questions);path.unlink();return result
        result=assess_inbox_review(self.vault,TriageStore(self.root),Delete(relationship='retained_source'),saved['review']['review_id'],now=datetime.now(timezone.utc),apply=True)
        self.assertEqual(result['status'],'stale')

    def test_recorded_history_closes_only_review_and_preserves_evidence(self):
        from second_brain_mcp.triage_inbox_resolution import assess_inbox_review
        uri='https://github.com/example/project/pull/42'
        saved=self.vault.save_memory(title='Published review',content='The review was published.',source_uri=uri,status='done')
        review=self.vault.append_review('Earlier handoff','Capture draft:\n- Provenance JSON: {"source_uri": "'+uri+'"}\nThe review is still unpublished.')
        before=(self.root/saved['path']).read_bytes()
        client=ChoiceFixture(relationship='historical_record')
        result=assess_inbox_review(self.vault,TriageStore(self.root),client,review['review_id'],now=datetime.now(timezone.utc),apply=True)
        self.assertEqual(result['status'],'resolved')
        self.assertEqual((self.root/saved['path']).read_bytes(),before)

    def test_uncertain_or_sensitive_review_is_not_resolved(self):
        from second_brain_mcp.triage_inbox_resolution import assess_inbox_review
        review=self.vault.append_review('Private','Private account detail.',privacy='sensitive')
        client=ChoiceFixture(relationship='historical_record')
        result=assess_inbox_review(self.vault,TriageStore(self.root),client,review['review_id'],now=datetime.now(timezone.utc),apply=True)
        self.assertEqual(result['status'],'excluded')
        self.assertEqual(client.calls,0)

    def test_retained_source_closes_intake_without_canonical_promotion(self):
        from second_brain_mcp.triage_inbox_resolution import assess_inbox_review
        saved=self.vault.ingest_source(title='Retained article',content='External article body.')
        before=(self.root/saved['summary_path']).read_bytes()
        result=assess_inbox_review(self.vault,TriageStore(self.root),ChoiceFixture(relationship='retained_source'),saved['review']['review_id'],now=datetime.now(timezone.utc),apply=True)
        self.assertEqual(result['status'],'resolved')
        self.assertEqual((self.root/saved['summary_path']).read_bytes(),before)
        self.assertIn(b'trust_zone: external',before)

    def test_low_confidence_history_is_retained(self):
        from second_brain_mcp.triage_inbox_resolution import assess_inbox_review
        uri='https://github.com/example/project/pull/42'
        self.vault.save_memory(title='Published review',content='Published.',source_uri=uri)
        review=self.vault.append_review('Earlier handoff','Capture draft:\n- Provenance JSON: {"source_uri": "'+uri+'"}\nUnpublished.')
        result=assess_inbox_review(self.vault,TriageStore(self.root),ChoiceFixture(relationship='historical_record',confidence=.5),review['review_id'],now=datetime.now(timezone.utc),apply=True)
        self.assertEqual(result['status'],'retained')

    def test_changed_evidence_during_jev_call_cannot_close_review(self):
        from second_brain_mcp.triage_inbox_resolution import assess_inbox_review
        uri='https://github.com/example/project/pull/42'
        saved=self.vault.save_memory(title='Published review',content='The review was published.',source_uri=uri)
        review=self.vault.append_review('Earlier handoff','Capture draft:\n- Provenance JSON: {"source_uri": "'+uri+'"}\nUnpublished.')
        path=self.root/saved['path']
        class Edit(ChoiceFixture):
            def evaluate(self,state,questions):
                result=super().evaluate(state,questions)
                path.write_bytes(path.read_bytes()+b'New evidence.\n')
                return result
        result=assess_inbox_review(self.vault,TriageStore(self.root),Edit(relationship='historical_record'),review['review_id'],now=datetime.now(timezone.utc),apply=True)
        self.assertEqual(result['status'],'stale')
