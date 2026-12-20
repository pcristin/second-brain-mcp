"""Semantic consolidation checks using existing exact-preview gardening fixtures."""
import unittest
from unittest.mock import patch
from second_brain_mcp.vault import Vault
from tests import test_gardening_actions as fixtures

class WorkflowGardeningTests(unittest.TestCase):
    def setUp(self):
        fixture=fixtures.GardeningActionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        for name in ('root','vault','add_duplicate_pages','commit_fixture','previews'):
            setattr(self,name,getattr(fixture,name))

    def test_jev_rejected_consolidation_leaves_sources_unchanged(self) -> None:
        import os
        from second_brain_mcp.triage_config import TriageConfig
        first,first_before,second,second_before=self.add_duplicate_pages()
        self.commit_fixture("duplicate canonical facts")
        proposal=next(item for item in self.previews() if item["kind"]=="consolidate")
        object.__setattr__(self.vault,'triage_config',TriageConfig(enabled=True))
        with patch.dict(os.environ,{'SECOND_BRAIN_JEV_WORKFLOW':'1'}), patch.object(Vault,'verify_consolidation',return_value={'safe_to_apply':False}):
            result=self.vault.apply_gardening(proposals=[proposal],operation_id='reject-semantic')
        self.assertEqual(result['items'][0]['outcome'],'conflict')
        self.assertEqual((self.root/first).read_bytes(),first_before)
        self.assertEqual((self.root/second).read_bytes(),second_before)

    def test_jev_guard_runs_outside_lock_and_preserves_idempotency(self) -> None:
        import os
        from second_brain_mcp.triage_config import TriageConfig
        from test_workflow_judgments import WorkflowClient
        self.add_duplicate_pages();self.commit_fixture("duplicate canonical facts")
        proposal=next(item for item in self.previews() if item["kind"]=="consolidate")
        client=WorkflowClient()
        client.change=lambda:self.assertEqual(getattr(self.vault._mutation_local,'canonical_depth',0),0)
        object.__setattr__(self.vault,'triage_config',TriageConfig(enabled=True,credential_fingerprint='test'))
        object.__setattr__(self.vault,'typesafe_client',client)
        with patch.dict(os.environ,{'SECOND_BRAIN_JEV_WORKFLOW':'1'}):
            first=self.vault.apply_gardening(proposals=[proposal],operation_id='guarded-consolidate')
            again=self.vault.apply_gardening(proposals=[proposal],operation_id='guarded-consolidate')
        self.assertEqual(first['items'][0]['outcome'],'applied')
        self.assertEqual(again['items'][0]['outcome'],'already_applied')
        self.assertEqual(len(client.calls),1)

    def test_internal_budget_failure_is_visible_without_counting_a_provider_call(self):
        from second_brain_mcp.triage_config import TriageConfig
        from second_brain_mcp.metrics import metrics_status
        self.add_duplicate_pages();self.commit_fixture('budget fixture')
        proposal=next(item for item in self.previews() if item['kind']=='consolidate')
        object.__setattr__(self.vault,'triage_config',TriageConfig(enabled=True))
        with patch.dict('os.environ',{'SECOND_BRAIN_JEV_WORKFLOW':'1'}),patch('second_brain_mcp.triage_store.TriageStore.reserve',return_value=False):
            result=self.vault.apply_gardening(proposals=[proposal],operation_id='budget-guard')
        self.assertEqual(result['items'][0]['outcome'],'conflict')
        summary=metrics_status(self.root)['jev']
        self.assertEqual(summary['by_reason']['local_budget_exhausted'],1)
        self.assertEqual(summary['by_decision']['withheld'],1)
        self.assertEqual(summary['provider_evaluations'],0)
