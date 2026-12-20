"""Public recall constraints must apply before bounded discovery."""
from pathlib import Path
import tempfile
import unittest

from second_brain_mcp.vault import Vault
from tests.second_brain_test_support import FakeOpenAIClient


class PublicRecallFilterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / 'wiki').mkdir()
        self.vault = Vault(self.root, openai_enabled=True, openai_client=FakeOpenAIClient(),
                           embedding_model='fixture', embedding_dimensions=3)

    def page(self, name, kind, body, *, scope='atlas'):
        path = self.root / 'wiki' / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f'---\ntitle: Orchid record\ntype: {kind}\nscope: {scope}\n'
                        f'privacy: personal\nstatus: active\n---\n{body}\n')

    def test_page_type_applies_before_lexical_cap_with_and_without_scope(self):
        for i in range(55):
            self.page(f'a{i:02}.md', 'concept', 'Daffodil violet')
        self.page('decisions/z.md', '', 'Daffodil violet')
        self.vault.rebuild_retrieval_index()
        for scope in (None, 'atlas'):
            with self.subTest(scope=scope):
                result = self.vault.recall_context('Daffodil violet', page_types=['decision'], limit=1,
                    include_recent=False, include_semantic=False, scope=scope)
                self.assertEqual([x['path'] for x in result['recommended_context']], ['wiki/decisions/z.md'])

    def test_page_type_applies_before_semantic_cap(self):
        for i in range(16):
            self.page(f'a{i:02}.md', 'concept', 'Same content.')
        self.page('decisions/z.md', '', 'Same content.')
        self.vault.reindex_embeddings()
        result = self.vault.recall_context('quartz', page_types=['decision'], limit=1,
            include_recent=False, mode='balanced')
        self.assertEqual([x['path'] for x in result['recommended_context']], ['wiki/decisions/z.md'])
        self.assertIn('semantic', result['recommended_context'][0]['rank_signals'])

    def test_scope_applies_before_semantic_cap_with_same_type_competitors(self):
        for i in range(16):
            self.page(f'a{i:02}.md', 'decision', 'Same content.', scope='other')
        self.page('decisions/z.md', '', 'Same content.')
        self.vault.reindex_embeddings()
        for refresh_index in (True, False):
            with self.subTest(refresh_index=refresh_index):
                result = self.vault.recall_context('quartz', page_types=['decision'], limit=1,
                    scope='atlas', include_recent=False, mode='balanced', refresh_index=refresh_index)
                self.assertEqual([x['path'] for x in result['recommended_context']], ['wiki/decisions/z.md'])
                self.assertIn('semantic', result['recommended_context'][0]['rank_signals'])
