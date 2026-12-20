"""An unembedded change refreshes visible metadata without rereading vector payloads."""
import sqlite3
import struct
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from second_brain_mcp.recall_semantic import SemanticRecallService
from second_brain_mcp.vault import Vault
from second_brain_mcp.vault_recall_adapter import semantic_recall_service


class SemanticProjectionTests(unittest.TestCase):
    def test_metadata_retraction_and_replaced_vector_match_uncached_rows(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            wiki = root / 'wiki'
            wiki.mkdir()
            for i in range(40):
                (wiki / f'{i}.md').write_text(f'# Title {i}\n\nEvidence number {i}.')
            vault = Vault(root, embedding_model='fixture', embedding_dimensions=128)
            vault.rebuild_retrieval_index()
            db = vault._retrieval_db_path()
            service = semantic_recall_service(vault)
            ctx = service.context
            metadata = {}
            def ranked(rows, query, limit, metadata_by_path=None):
                if metadata_by_path is not None:
                    metadata.clear()
                    metadata.update(metadata_by_path)
                return sorted(rows, key=lambda r: r['path'])
            search = SemanticRecallService(replace(ctx, ensure_fresh=lambda: True, rank_results=ranked)).search
            query = [1., 0.] + [0.] * 126
            lineage = (ctx.provider, ctx.space_id, ctx.model, ctx.dimensions)
            def vector(x, y):
                return struct.pack('<128f', x, y, *([0.] * 126))
            with sqlite3.connect(db) as conn:
                rows = conn.execute('SELECT chunk_id,embedding_hash FROM chunks ORDER BY path').fetchall()
                conn.executemany('INSERT INTO chunk_embeddings VALUES(?,?,?,?,?,?,?,?)',
                                 [(cid, digest, *lineage, vector(0, 1), 'now') for cid, digest in rows])
            connect = sqlite3.connect
            def checked(expected_payload_read):
                statements = []
                def traced(*args, **kwargs):
                    conn = connect(*args, **kwargs)
                    conn.set_trace_callback(statements.append)
                    return conn
                with patch.object(sqlite3, 'connect', traced):
                    actual = search(query, 50, query='')
                self.assertEqual(actual, search(query, 50, query='', refresh_index=False))
                self.assertEqual(any('SELECT chunks.path' in s and 'embedding_blob' in s for s in statements),
                                 expected_payload_read)
                return actual
            checked(True)
            (wiki / 'new.md').write_text('# Unembedded\nNew evidence.')
            self.assertTrue(vault._ensure_fresh_retrieval_index())
            self.assertFalse(any(r['title'] == 'Unembedded' for r in checked(False)))
            with connect(db) as conn:
                conn.execute("UPDATE documents SET title='Revised',status='blocked' WHERE path='wiki/0.md'")
                conn.execute("UPDATE chunks SET text='New snippet.' WHERE path='wiki/0.md'")
            revised = checked(False)[0]
            self.assertIn('New snippet.', revised['snippet'])
            self.assertEqual(revised['title'], 'Revised')
            self.assertEqual(metadata[revised['path']]['status'], 'blocked')
            (wiki / '0.md').unlink()
            self.assertTrue(vault._ensure_fresh_retrieval_index())
            self.assertEqual(len(checked(False)), 39)
            with connect(db) as conn:
                conn.execute('UPDATE chunk_embeddings SET embedding_blob=? WHERE chunk_id=?',
                             (vector(1, 0), rows[1][0]))
            self.assertEqual(checked(True)[0]['score'], 1)
            # The embedding still exists while its chunk hash mismatches. If
            # direct SQL restores the join, the row is absent from the matrix.
            with connect(db) as conn:
                conn.execute("UPDATE chunks SET embedding_hash='hidden' WHERE chunk_id=?", (rows[1][0],))
            self.assertEqual(len(checked(False)), 38)
            with connect(db) as conn:
                conn.execute("UPDATE chunks SET embedding_hash=? WHERE chunk_id=?", (rows[1][1], rows[1][0]))
            self.assertEqual(checked(True)[0]['score'], 1)
            with connect(db) as conn:
                conn.execute("DELETE FROM chunk_embeddings WHERE chunk_id=?", (rows[1][0],))
            self.assertEqual(len(checked(False)), 38)
            with connect(db) as conn:
                conn.execute("INSERT INTO chunk_embeddings VALUES(?,?,?,?,?,?,?,?)",
                             (*rows[1], *lineage, vector(-1, 0), 'later'))
            self.assertEqual(checked(True)[0]['score'], -1)
