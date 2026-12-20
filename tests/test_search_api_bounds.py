import json
from triage_test_support import GitVaultTestCase
from second_brain_mcp.tool_executor import ToolExecutor


class SearchApiBoundsTests(GitVaultTestCase):
    def seed(self):
        for i in range(15):
            self.write(f'wiki/concepts/{i:02}.md',f'---\ntitle: Search {i}\ntype: concept\ntrust_zone: canonical\n---\n# Search\n'+'needle '+ '漢字'*10000)
        self.git('add','.');self.git('commit','-qm','search evidence')

    def test_default_response_is_bounded_for_long_multibyte_lines(self):
        self.seed();result=ToolExecutor(self.vault).execute('search_wiki',{'query':'needle'})
        self.assertFalse(result.is_error)
        self.assertLess(len(json.dumps(result.to_wire(),ensure_ascii=False).encode()),64000)
        self.assertEqual(len(result.structured_content['items']),10)
        self.assertTrue(result.structured_content['next_cursor'])

    def test_pages_do_not_repeat_and_changed_evidence_invalidates_cursor(self):
        self.seed();executor=ToolExecutor(self.vault)
        first=executor.execute('search_wiki',{'query':'needle','limit':3})
        self.assertFalse(first.is_error)
        first=first.structured_content
        second=executor.execute('search_wiki',{'query':'needle','limit':3,'cursor':first['next_cursor']}).structured_content
        self.assertFalse({i['path'] for i in first['items']} & {i['path'] for i in second['items']})
        self.write('wiki/concepts/new.md','---\ntitle: needle\ntype: concept\n---\nneedle new')
        stale=executor.execute('search_wiki',{'query':'needle','limit':3,'cursor':first['next_cursor']}).structured_content
        self.assertEqual(stale['status'],'stale_cursor')
        self.assertEqual(stale['items'],[])
