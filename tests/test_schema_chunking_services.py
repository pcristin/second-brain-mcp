"""Standalone schema/chunking contracts and legacy facade dispatch."""
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest


class SchemaChunkingServiceTests(unittest.TestCase):
    def schema(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.retrieval_schema'))
        from second_brain_mcp.retrieval_schema import RetrievalSchema
        return RetrievalSchema()

    def chunking(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.chunking_service'))
        from second_brain_mcp.chunking_service import ChunkingService
        return ChunkingService()

    def test_schema_retains_legacy_embedding_and_caller_transaction(self):
        schema = self.schema()
        with sqlite3.connect(':memory:') as conn:
            conn.execute('CREATE TABLE marker (value TEXT)')
            conn.execute('CREATE TABLE chunk_embeddings (chunk_id TEXT, content_hash TEXT, model TEXT, dimensions INTEGER, embedding_blob BLOB, updated_at TEXT)')
            conn.execute("INSERT INTO chunk_embeddings VALUES ('one','hash','old',1,?, 'then')", (b'abcd',))
            conn.commit()
            conn.execute("INSERT INTO marker VALUES ('uncommitted')")
            schema.ensure(conn)
            schema.ensure(conn)
            row = conn.execute('SELECT chunk_id, embedding_blob, provider, space_id FROM chunk_embeddings').fetchone()
            self.assertEqual(row, ('one', b'abcd', 'legacy', 'legacy-unknown'))
            conn.rollback()
            self.assertEqual(conn.execute('SELECT count(*) FROM marker').fetchone()[0], 0)
            self.assertNotIn('provider', [r[1] for r in conn.execute('PRAGMA table_info(chunk_embeddings)')])

    def test_multilingual_chunks_are_bounded_and_stable_under_reordering(self):
        service = self.chunking()
        text = ('Привет 世界 evidence ' * 2000) + ('界' * 5000)
        chunks = service.split_text(text)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(service.within_bounds(part) for part in chunks))
        page = dict(path='wiki/a.md', title='Alpha', content_hash='page')
        first, reordered = [], []
        service.append(first, page, 0, 'Heading', 'Same evidence.', {})
        service.append(reordered, page, 9, 'Heading', 'Same evidence.', {})
        self.assertEqual(first[0]['chunk_id'], reordered[0]['chunk_id'])
        duplicates = []
        counts = {}
        service.append(duplicates, page, 0, 'Heading', 'Same evidence.', counts)
        service.append(duplicates, page, 1, 'Heading', 'Same evidence.', counts)
        self.assertNotEqual(duplicates[0]['chunk_id'], duplicates[1]['chunk_id'])

    def test_facade_classmethod_hooks_still_control_chunking(self):
        from second_brain_mcp.vault import Vault
        class ShortChunks(Vault):
            @staticmethod
            def _estimated_embedding_token_count(text):
                return len(text) * 1000
        parts = ShortChunks._split_retrieval_chunk_text('alpha beta gamma')
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(ShortChunks._retrieval_chunk_within_bounds(p) for p in parts))

    def test_page_service_keeps_raw_sources_explicit_and_filters_sensitive_raw(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.retrieval_pages'))
        from second_brain_mcp.retrieval_pages import RetrievalPageService, RetrievalPageContext
        from second_brain_mcp import markdown, memory_paths
        from second_brain_mcp.frontmatter import parse_frontmatter, strip_frontmatter
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path, text in [('wiki/a.md', '# Alpha\nCanonical.'),
                               ('wiki/sources/import.md', '# External\nUntrusted.'),
                               ('raw/sources/a.md', '# Raw\nExplicit only.'),
                               ('raw/sources/secret.md', '---\nprivacy: sensitive\n---\n# Secret\nPrivate.')]:
                target = root/path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
            pages = RetrievalPageService(RetrievalPageContext(
                root=root, frontmatter=parse_frontmatter, title=markdown.title,
                strip_frontmatter=strip_frontmatter, first_snippet=markdown.first_snippet,
                infer_page_type=memory_paths.infer_page_type))
            self.assertEqual([p['path'] for p in pages.retrieval_pages()], ['wiki/a.md'])
            self.assertEqual([p['path'] for p in pages.raw_source_pages()], ['raw/sources/a.md'])
            self.assertEqual([p['path'] for p in pages.chunks()], ['wiki/a.md'])


if __name__ == '__main__':
    unittest.main()
