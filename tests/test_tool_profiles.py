import os
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from second_brain_mcp.tool_catalog import tool_definitions
from second_brain_mcp.tool_executor import ToolExecutor


class ToolProfileTests(GitVaultTestCase):
    def test_core_catalog_and_execution_reject_hidden_admin_tool(self):
        with patch.dict(os.environ,{'SECOND_BRAIN_TOOL_PROFILE':'core'}):
            names={t['name'] for t in tool_definitions(True,False)}
            self.assertIn('recall_context',names)
            self.assertIn('manage_task',names)
            self.assertTrue({'personal_agenda', 'situation_overview', 'check_conditions'} <= names)
            self.assertNotIn('consolidate_memories',names)
            self.assertNotIn('rebuild_retrieval_index',names)
            result=ToolExecutor(self.vault).execute('rebuild_retrieval_index',{})
            self.assertTrue(result.is_error)
            self.assertIn('profile',result.content[0]['text'])

    def test_default_keeps_all_names_but_gates_writes_and_openai(self):
        with patch.dict(os.environ,{'SECOND_BRAIN_TOOL_PROFILE':'all'}):
            full={t['name'] for t in tool_definitions(True,True)}
            self.assertEqual(len(full),61)
            limited={t['name'] for t in tool_definitions(False,False)}
            self.assertNotIn('save_memory',limited)
            self.assertNotIn('manage_task',limited)
            self.assertNotIn('capture_memory',limited)
            self.assertIn('verify_consolidation',limited)
            self.assertTrue({'personal_agenda', 'situation_overview', 'check_conditions'} <= limited)
            self.assertTrue({'daily_briefing','inventory_status','troubleshoot'} <= limited)

    def test_invalid_profile_fails_startup_instead_of_silently_exposing_tools(self):
        with patch.dict(os.environ,{'SECOND_BRAIN_TOOL_PROFILE':'typo'}):
            with self.assertRaisesRegex(ValueError,'profile'):
                ToolExecutor(self.vault)
