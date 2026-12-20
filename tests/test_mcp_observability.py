import json
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.metrics import metrics_status


class ObservabilityTests(GitVaultTestCase):
    def test_budget_failure_is_visible_separately_from_rpc_success(self):
        response={'status':'unavailable','checks':{},'sources':[],'warnings':['local_budget_exhausted'],
                  'cache_hit':False,'request_sha256':'','policy_version':'jev-workflow-v1','model':'jev-1.13.0',
                  'resolved_path':'','aliases_persisted':False}
        with patch.object(type(self.vault),'resolve_entity',return_value=response):
            result=ToolExecutor(self.vault).execute('resolve_entity',{'mention':'Example','context':'Private context sentinel','candidate_paths':['wiki/a.md']})
        self.assertFalse(result.is_error)
        status=metrics_status(self.root)
        self.assertEqual(status['tool_calls']['ok'],1)
        self.assertEqual(status['jev']['by_status']['unavailable'],1)
        self.assertEqual(status['jev']['by_reason']['local_budget_exhausted'],1)
        self.assertNotIn('Private context sentinel',(self.root/'.second-brain-cache/metrics.jsonl').read_text())

    def test_missing_page_and_bad_cursor_are_actionable_without_echoing_paths(self):
        result=ToolExecutor(self.vault).execute('read_page',{'path':'wiki/private-sentinel.md'})
        self.assertTrue(result.is_error)
        self.assertIn('not_found',result.content[0]['text'])
        self.assertNotIn('private-sentinel',str(result.to_wire()))
        result=ToolExecutor(self.vault).execute('search_wiki',{'query':'x','cursor':'bad'})
        self.assertTrue(result.is_error)
        self.assertIn('invalid_search_cursor',result.content[0]['text'])

    def test_health_exposes_actual_capabilities_without_credentials(self):
        from second_brain_mcp.capabilities import capability_status
        with patch.dict('os.environ',{'SECOND_BRAIN_JEV_WORKFLOW':'0','SECOND_BRAIN_TOOL_PROFILE':'core'}):
            state=capability_status(self.vault)
        self.assertFalse(state['jev']['workflow_enabled'])
        self.assertEqual(state['tool_profile'],'core')
        self.assertEqual(state['ingestion_novelty'],'caller_driven')
        self.assertNotIn('credential',json.dumps(state))

    def test_cache_hits_do_not_count_as_provider_evaluations(self):
        from dataclasses import replace
        from test_workflow_judgments import WorkflowClient
        self.write('wiki/a.md','---\ntype: concept\nprivacy: personal\n---\nAtlas is Alice’s software project.')
        vault=replace(self.vault,typesafe_client=WorkflowClient(),triage_config=replace(self.vault.triage_config,enabled=True))
        with patch.dict('os.environ',{'SECOND_BRAIN_JEV_WORKFLOW':'1'}):
            executor=ToolExecutor(vault)
            args={'mention':'Atlas','context':'Alice’s software project','candidate_paths':['wiki/a.md']}
            first=executor.execute('resolve_entity',args)
            second=executor.execute('resolve_entity',args)
        self.assertFalse(first.is_error);self.assertFalse(second.is_error)
        self.assertTrue(second.structured_content['cache_hit'])
        status=metrics_status(self.root)['jev']
        self.assertEqual(status['provider_evaluations'],1)
        self.assertEqual(status['provider_input_tokens'],100)
        self.assertEqual(status['cache_hits'],1)

    def test_transient_provider_failure_keeps_its_safe_reason(self):
        from dataclasses import replace
        from second_brain_mcp.typesafe_client import TypeSafeError
        class FailedProvider:
            def evaluate(self,state,questions):raise TypeSafeError('transient')
        self.write('wiki/a.md','---\ntype: concept\nprivacy: personal\n---\nAtlas belongs to Alice.')
        vault=replace(self.vault,typesafe_client=FailedProvider(),triage_config=replace(self.vault.triage_config,enabled=True))
        with patch.dict('os.environ',{'SECOND_BRAIN_JEV_WORKFLOW':'1'}):
            result=ToolExecutor(vault).execute('resolve_entity',{'mention':'Atlas','context':'Alice','candidate_paths':['wiki/a.md']})
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content['status'],'unavailable')
        summary=metrics_status(self.root)['jev']
        self.assertEqual(summary['by_reason'].get('provider_transient'),1)
        self.assertEqual(summary['by_provider_outcome'].get('provider_transient'),1)
