"""Preserve FTS document and passage tie breaks even at a candidate cutoff."""
import sqlite3
import unittest
from contextlib import closing

from second_brain_mcp.fts_documents import best_documents


class FtsDocumentTiesTests(unittest.TestCase):
    def test_equal_rank_ties_cross_the_limit_in_reverse_path_and_ordinal_order(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                CREATE TABLE documents(path TEXT PRIMARY KEY, title TEXT, trust_zone TEXT);
                CREATE TABLE chunks(chunk_id TEXT PRIMARY KEY, path TEXT, ordinal INTEGER);
                CREATE VIRTUAL TABLE chunk_fts USING fts5(chunk_id UNINDEXED, title, text);
                INSERT INTO chunk_fts(chunk_fts, rank) VALUES('rank', 'bm25(0,100,0)');
            """)
            for i in reversed(range(75)):
                path = f'wiki/{i:02d}.md'
                db.execute("INSERT INTO documents VALUES (?, '', ?)", (path, 'external' if i==0 else 'canonical'))
                for ordinal in (2, 1, 0):
                    key = f'{path}-{ordinal}'
                    db.execute('INSERT INTO chunks VALUES (?,?,?)', (key, path, ordinal))
                    db.execute("INSERT INTO chunk_fts VALUES (?, '', 'same evidence')", (key,))
            for limit in (1, 12, 50):
                hits = best_documents(db, 'evidence', '', limit)
                self.assertEqual([row[0] for row in hits], [f'wiki/{i:02d}.md' for i in range(1,limit+1)])
                self.assertTrue(all(ordinal == 0 and rank < 0 for _,_,ordinal,rank in hits))
