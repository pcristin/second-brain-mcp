"""Search/index service boundaries exercised with real files, SQLite and locks."""
from contextlib import nullcontext
import hashlib
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from second_brain_mcp import vault_search


class SearchIndexServiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        return target

    def search(self):
        service = getattr(vault_search, 'SearchService', None)
        self.assertIsNotNone(service, 'Search must be usable without Vault inheritance')
        from second_brain_mcp.search_context import SearchContext
        from second_brain_mcp import markdown
        from second_brain_mcp.frontmatter import parse_frontmatter
        from second_brain_mcp.retrieval import search_terms, fts_query
        from second_brain_mcp.file_rollback import reject_symlink_path
        from second_brain_mcp.retrieval_schema import RetrievalSchema
        return service(SearchContext(
            root=self.root, database_path=self.root/'retrieval.sqlite3',
            read_snapshot=lambda: nullcontext(1), ensure_recovered=lambda: None,
            safe_path=lambda path: reject_symlink_path(self.root, path),
            search_terms=search_terms, fts_query=fts_query, frontmatter=parse_frontmatter,
            title=markdown.title, ensure_schema=RetrievalSchema.ensure,
            is_fresh=lambda conn: False, memory_graph=lambda: None))

    def test_search_snapshot_hashes_exact_bytes_and_rejects_symlink(self):
        service = self.search()
        target = self.write('wiki/a.md', '')
        raw = b'# Alpha\r\nEvidence.\r\n'
        target.write_bytes(raw)
        result = service.read_page_snapshot('wiki/a.md')
        self.assertEqual(result['content'], '# Alpha\nEvidence.\n')
        self.assertEqual(result['content_sha256'], hashlib.sha256(raw).hexdigest())
        (self.root/'wiki/link.md').symlink_to(target)
        with self.assertRaises(ValueError):
            service.read_page_snapshot('wiki/link.md')

    def test_stale_fts_falls_back_and_raw_sources_stay_explicit(self):
        service = self.search()
        self.write('wiki/policy.md', '# Alpha policy\nAlpha canonical evidence.')
        self.write('wiki/sources/external.md', '# Alpha external\nAlpha untrusted material.')
        self.write('raw/sources/import.md', '# Alpha import\nAlpha raw evidence.')
        with sqlite3.connect(service.context.database_path) as conn:
            service.context.ensure_schema(conn)
        result = service.search_wiki('Alpha')
        self.assertEqual([item['path'] for item in result], ['wiki/policy.md'])
        self.assertEqual([item['path'] for item in service.search_sources('Alpha')], ['raw/sources/import.md'])

    def test_facade_preserves_read_and_recent_snapshot_hooks(self):
        from second_brain_mcp.vault import Vault
        vault = Vault(self.root)
        with patch.object(Vault, 'read_page_snapshot', return_value={'content': 'override'}) as read:
            self.assertEqual(vault.read_page('wiki/a.md'), 'override')
            read.assert_called_once_with('wiki/a.md')
        with patch.object(Vault, '_list_recent_snapshot', return_value=[]) as recent:
            self.assertEqual(vault.list_recent(3), [])
            recent.assert_called_once_with(3)

    def test_facade_preserves_lexical_search_hooks(self):
        from second_brain_mcp.vault import Vault
        vault = Vault(self.root)
        for method, pages_hook in [('search_wiki', '_searchable_markdown_pages'),
                                   ('search_sources', '_source_markdown_pages')]:
            with self.subTest(method=method), \
                 patch.object(Vault, '_search_wiki_fts', return_value=None), \
                 patch.object(Vault, pages_hook, return_value=[]) as pages, \
                 patch.object(Vault, '_search_markdown_pages', return_value=[]) as search:
                self.assertEqual(getattr(vault, method)('Alpha'), [])
                pages.assert_called_once_with()
                search.assert_called_once_with(['alpha'], [])

    def test_facade_preserves_fts_snippet_hook(self):
        from second_brain_mcp.vault import Vault
        self.write('wiki/policy.md', '# Alpha\nOriginal evidence.')
        vault = Vault(self.root)
        vault.rebuild_retrieval_index()
        with patch.object(Vault, '_expanded_chunk_snippet', return_value='override') as snippet:
            result = vault.search_wiki('Alpha')
            self.assertEqual(result[0]['matches'], ['override'])
            self.assertTrue(snippet.called)

    def test_facade_preserves_locked_freshness_hook(self):
        from second_brain_mcp.vault import Vault
        vault = Vault(self.root)
        vault.rebuild_retrieval_index()
        with sqlite3.connect(vault._retrieval_db_path()) as conn, \
             patch.object(Vault, '_retrieval_index_is_fresh_locked', return_value=False) as check:
            self.assertFalse(vault._retrieval_index_is_fresh(conn))
            check.assert_called_once_with(conn)

    def test_facade_preserves_forget_index_cleanup_hook(self):
        from second_brain_mcp.vault import Vault
        self.write('wiki/concepts/alpha.md', '---\ntitle: Alpha\ntype: concept\ntrust_zone: canonical\n---\n# Alpha\nEvidence.')
        vault = Vault(self.root, write_enabled=True)
        preview = vault.forget_memory('wiki/concepts/alpha.md', reason='fixture')
        with patch.object(Vault, '_remove_index_links', return_value=[]) as cleanup:
            result = vault.forget_memory('wiki/concepts/alpha.md', reason='fixture',
                                         confirmation_digest=preview['confirmation_digest'])
            self.assertEqual(result['action'], 'forgotten')
            cleanup.assert_called_once_with('wiki/concepts/alpha.md', 'Alpha')

    def test_facade_preserves_embedding_schema_and_codec_hooks(self):
        from second_brain_mcp.vault import Vault
        vault = Vault(self.root)
        entry = dict(path='wiki/a.md', title='A', content_hash='abc',
                     model='fixture', dimensions=1, embedding=[1.0])
        with patch.object(Vault, '_ensure_embedding_schema', wraps=Vault._ensure_embedding_schema) as schema, \
             patch.object(Vault, '_embedding_to_blob', wraps=Vault._embedding_to_blob) as encode, \
             patch.object(Vault, '_embedding_from_blob', wraps=Vault._embedding_from_blob) as decode:
            vault._write_embedding_cache({'entries': {'a': entry}})
            result = vault._load_embedding_cache()
            self.assertEqual(result['entries']['a']['embedding'], [1.0])
            self.assertEqual(schema.call_count, 2)
            encode.assert_called_once_with([1.0])
            self.assertEqual(decode.call_count, 1)

    def index(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.index_management'),
                             'Index management needs its own service')
        from tests.search_index_service_support import standalone_index
        return standalone_index(self.root)

    def test_index_rebuild_incremental_update_and_delete_without_vault(self):
        index = self.index()
        page = self.write('wiki/policy.md', '# Alpha\nOriginal evidence.')
        self.write('wiki/stable.md', '# Beta\nStable evidence.')
        result = index.rebuild()
        self.assertEqual(result['documents'], 2)
        before = index.generation()
        page.write_text('# Alpha\nReplacement evidence.')
        self.assertTrue(index.ensure_fresh())
        self.assertEqual(index.generation(), before+1)
        with sqlite3.connect(index.context.database_path) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM chunk_fts WHERE chunk_fts MATCH 'Replacement'").fetchone()[0], 1)
        page.unlink()
        self.assertTrue(index.ensure_fresh())
        with sqlite3.connect(index.context.database_path) as conn:
            self.assertEqual(conn.execute('SELECT path FROM documents').fetchall(), [('wiki/stable.md',)])

    def test_failed_graph_update_leaves_index_unready_then_recovers(self):
        index = self.index()
        page = self.write('wiki/policy.md', '# Alpha\nOriginal evidence.')
        index.rebuild()
        page.write_text('# Alpha\nReplacement evidence.')
        with patch.object(type(index.context.refresher), '_update_claim_graph', side_effect=ValueError('fixture failure')):
            self.assertFalse(index.ensure_fresh())
        with sqlite3.connect(index.context.database_path) as conn:
            self.assertFalse(index.is_fresh(conn))
            self.assertEqual(conn.execute("SELECT value FROM index_metadata WHERE key='refresh_state'").fetchone()[0], 'updating')
        self.assertTrue(index.ensure_fresh())

    def test_memo_is_published_after_full_and_incremental_refresh(self):
        index = self.index()
        from second_brain_mcp.vault_refresh import RecallRefreshMemo, bind_recall_refresh
        self.write('wiki/policy.md', '# Alpha\nOriginal evidence.')
        memo = RecallRefreshMemo(self.root.as_posix())
        with bind_recall_refresh(memo):
            index.rebuild()
            self.assertTrue(memo.result)
            self.assertEqual(memo.index_generation, str(index.generation()))
        changed = self.write('wiki/policy.md', '# Alpha\nChanged evidence.')
        next_memo = RecallRefreshMemo(self.root.as_posix())
        with bind_recall_refresh(next_memo):
            self.assertTrue(index.ensure_fresh())
            self.assertEqual(next_memo.page_texts['wiki/policy.md'], changed.read_text())
            self.assertEqual(next_memo.index_generation, str(index.generation()))


if __name__ == '__main__':
    unittest.main()
