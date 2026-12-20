import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from second_brain_mcp.semantic_corpus import corpus_rows


class SemanticCorpusTests(unittest.TestCase):
    def test_reuse_and_cross_connection_invalidation(self):
        with TemporaryDirectory() as directory:
            db = Path(directory) / "index"
            with sqlite3.connect(db) as writer:
                for table in ("documents", "chunks", "chunk_embeddings"):
                    writer.execute(f"CREATE TABLE {table}(value text)")
                    writer.execute(f"INSERT INTO {table} VALUES ('a')")
            load = Mock(return_value=[('p', 'title', 'heading', 'text', b'x', 'concept', 'active', 0)])
            def snapshot(lineage=('fixture',)):
                conn = sqlite3.connect(db)
                try:
                    return corpus_rows(conn, db, lineage, lambda: load())
                finally:
                    conn.close()
            self.assertEqual(snapshot(), snapshot())
            self.assertEqual(load.call_count, 1)
            for table in ("documents", "chunks", "chunk_embeddings"):
                for sql in (f"INSERT INTO {table} VALUES ('b')", f"UPDATE {table} SET value='c'", f"DELETE FROM {table}"):
                    with sqlite3.connect(db) as other:
                        other.execute(sql)
                    prior = load.call_count
                    snapshot()
                    self.assertEqual(load.call_count, prior + 1)
            prior = load.call_count
            snapshot(('other provider',))
            self.assertEqual(load.call_count, prior + 1)
