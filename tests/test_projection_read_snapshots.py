"""Read one committed SQLite projection while a WAL writer publishes another."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from second_brain_mcp.health_probes import IndexHealthContext, IndexHealthService
from second_brain_mcp.vault import Vault


class ProjectionReadSnapshotTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'wiki').mkdir()
        self.page = self.root / 'wiki/policy.md'
        self.page.write_text('# Policy\n\nSesame original evidence.')
        self.vault = Vault(self.root)
        self.writer = Vault(self.root)
        self.vault.rebuild_retrieval_index()
        self.database = self.vault._retrieval_db_path()
        with sqlite3.connect(self.database) as conn:
            self.assertEqual(conn.execute('PRAGMA journal_mode=WAL').fetchone(), ('wal',))

    def test_fts_snippet_comes_from_the_same_projection_as_its_rank(self):
        expand = self.vault._expanded_chunk_snippet
        def publish_before_expanding(conn, path, ordinal):
            self.page.write_text('# Policy\n\nUnrelated replacement.')
            self.assertTrue(self.writer._ensure_fresh_retrieval_index())
            return expand(conn, path, ordinal)
        with patch.object(Vault, '_expanded_chunk_snippet', staticmethod(publish_before_expanding)):
            hits = self.vault.search_wiki('Sesame')
        self.assertIn('Sesame original', hits[0]['matches'][0])
        self.assertFalse(self.vault.search_wiki('Sesame'))

    def test_health_counts_come_from_the_projection_validated_as_fresh(self):
        def fresh(conn):
            result = self.vault._retrieval_index_is_fresh(conn)
            self.page.unlink()
            self.assertTrue(self.writer._ensure_fresh_retrieval_index())
            return result
        service = IndexHealthService(IndexHealthContext(
            self.database, self.vault._embedding_lineage,
            self.vault._ensure_retrieval_schema, fresh))
        status = service.retrieval()
        self.assertTrue(status['fresh'])
        self.assertEqual((status['document_count'], status['chunk_count']), (1, 1))

    def test_coverage_counts_do_not_mix_before_and_after_hard_deletion(self):
        lineage = self.vault._embedding_lineage()
        with sqlite3.connect(self.database) as conn:
            conn.execute("""INSERT INTO chunk_embeddings SELECT chunk_id, embedding_hash,
                ?, ?, ?, ?, zeroblob(4), 'known' FROM chunks""",
                (lineage.provider, lineage.space_id, lineage.model, lineage.dimensions))
        def schema(conn):
            self.vault._ensure_retrieval_schema(conn)
            def publish_after_chunk_count(query):
                if 'FROM chunk_embeddings' in query:
                    conn.set_trace_callback(None)
                    self.page.unlink()
                    self.writer._ensure_fresh_retrieval_index()
            conn.set_trace_callback(publish_after_chunk_count)
        service = IndexHealthService(IndexHealthContext(
            self.database, lambda: lineage, schema, self.vault._retrieval_index_is_fresh))
        status = service.coverage()
        self.assertFalse(self.page.exists())
        self.assertEqual((status['chunk_count'], status['matching_embeddings']), (1, 1))
