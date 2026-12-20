from triage_test_support import GitVaultTestCase

class ToolTests(GitVaultTestCase):
    def test_status_with_operational_ledger_matches_output_contract(self):
        from jsonschema import Draft202012Validator
        from second_brain_mcp.tool_catalog import tool_definitions
        from second_brain_mcp.triage_store import TriageStore
        TriageStore(self.root)
        schema=next(t['outputSchema'] for t in tool_definitions(write_enabled=True) if t['name']=='triage_status')
        status=self.vault.triage_status()
        self.assertEqual(status['operational_failures'],{})
        self.assertEqual(list(Draft202012Validator(schema).iter_errors(status)),[])

    def test_caller_cannot_supply_scores_or_arbitrary_paths(self):
        from jsonschema import Draft202012Validator
        from second_brain_mcp.tool_catalog import tool_definitions
        schema=next(t['inputSchema'] for t in tool_definitions(write_enabled=True) if t['name']=='apply_triage')
        for extra in ({'confidence':1},{'mode':'automatic'},{'path':'wiki/arbitrary.md'}):
            self.assertTrue(list(Draft202012Validator(schema).iter_errors({'proposal_ids':['a'*64],'operation_id':'apply',**extra})))

    def test_tools_registered_without_openai(self):
        from second_brain_mcp.tool_catalog import tool_definitions
        from second_brain_mcp.tool_registry import build_tool_registry
        definitions={t['name']:t for t in tool_definitions(write_enabled=True,openai_enabled=False)}
        names={'list_projects','register_project','preview_triage','apply_triage','triage_status'}
        self.assertTrue(names<=definitions.keys(),'triage tools missing')
        self.assertTrue(names<=build_tool_registry(self.vault).keys())
        self.assertFalse(definitions['apply_triage']['inputSchema']['additionalProperties'])
        self.assertFalse({'confidence','mode','path'}&definitions['apply_triage']['inputSchema']['properties'].keys())
        readonly={t['name'] for t in tool_definitions(write_enabled=False)}
        self.assertFalse({'apply_triage','register_project'}&readonly)

    def test_status_read_does_not_create_disabled_ledger(self):
        self.assertTrue(hasattr(self.vault,'triage_status'),'triage status missing')
        self.assertFalse(self.vault.triage_status()['enabled'])
        self.assertFalse((self.root/'.second-brain-state/triage.sqlite3').exists())

    def test_stale_proposal_error_is_actionable_without_private_details(self):
        from second_brain_mcp.tool_executor import ToolExecutor
        from second_brain_mcp.vault import Vault
        class StaleVault(Vault):
            def apply_triage(self,**arguments):raise ValueError('stale_source')
        result=ToolExecutor(StaleVault(self.root,write_enabled=True)).execute('apply_triage',{'proposal_ids':['a'*64],'operation_id':'apply'})
        self.assertTrue(result.is_error);self.assertEqual(result.content[0]['text'],'invalid tool arguments: stale_source')
