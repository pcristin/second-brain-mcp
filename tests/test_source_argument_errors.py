"""Invalid provenance must be actionable without exposing caller paths."""
from second_brain_test_support import VaultTestCase
from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault


class SourceArgumentErrorTests(VaultTestCase):
    def test_absolute_source_is_a_safe_validation_error_without_writing(self):
        _, root = self.make_root()
        result = ToolExecutor(Vault(root, write_enabled=True)).execute('save_memory', {
            'title': 'A decision', 'content': 'Use the shared service.',
            'sources': ['/private/sentinel/source.md'],
        })
        self.assertTrue(result.is_error)
        self.assertEqual(result.content[0]['text'],
                         'invalid tool arguments: sources must be vault-relative paths or URLs')
        self.assertNotIn('sentinel', str(result.to_wire()))
        self.assertEqual(list((root / 'wiki').rglob('*decision*.md')), [])
