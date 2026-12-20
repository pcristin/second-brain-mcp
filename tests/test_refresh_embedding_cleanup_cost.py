"""A clean embedding projection never reads or copies vector blobs during refresh."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.search_index_service_support import standalone_index


class EmbeddingCleanupTests(unittest.TestCase):
    def test_clean_embeddings_do_not_access_vector_payloads_on_append(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root/'wiki').mkdir()
            page = root/'wiki/a.md'
            page.write_text('# A\n\nEvidence.')
            index = standalone_index(root)
            index.rebuild()
            with sqlite3.connect(index.context.database_path) as conn:
                conn.execute("""INSERT INTO chunk_embeddings
                    SELECT chunk_id, embedding_hash, 'load','s','m',3,zeroblob(12),'now' FROM chunks""")
            page.write_text(page.read_text() + '\n\n## Second\nMore evidence.')
            accesses = []
            original = sqlite3.connect
            def traced(*args, **kwargs):
                conn = original(*args, **kwargs)
                def watch(action, table, column, _database, _source):
                    if action == sqlite3.SQLITE_READ and table == 'chunk_embeddings' and column == 'embedding_blob':
                        accesses.append(column)
                    return sqlite3.SQLITE_OK
                conn.set_authorizer(watch)
                return conn
            with patch.object(sqlite3, 'connect', traced):
                self.assertEqual(index.refresh_status(), 'incremental')
            self.assertEqual(accesses, [])
