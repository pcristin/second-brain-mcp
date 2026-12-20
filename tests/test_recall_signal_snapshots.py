import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from second_brain_mcp.memory_graph import MemoryGraph
from second_brain_mcp.vault import Vault
from second_brain_mcp.vault_refresh import RecallRefreshMemo, bind_recall_refresh


class RecallSignalSnapshotsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_graph_matches_sql_across_edits_rollbacks_and_wildcards(self):
        graph = MemoryGraph(self.root, self.root/'graph.db')
        graph.store.ensure_schema()

        def check():
            for query in ('signal', 'SIGNAL ref él', 'ig __ ab_cd', 'after', 'old', 'hidden'):
                for allowed in (None, {'b'}):
                    with self.subTest(query=query, allowed=allowed):
                        with patch('second_brain_mcp.memory_graph.graph_rows', return_value=None):
                            expected = graph.recall_results(query, allowed_paths=allowed)
                        self.assertEqual(graph.recall_results(query, allowed_paths=allowed), expected)

        with sqlite3.connect(graph.database) as conn:
            conn.executemany("INSERT INTO memory_pages VALUES (?, ?, ?, '', '')", (
                ('a', 'Alpha', 'canonical'), ('b', 'Beta', 'reviewed'), ('c', 'Gamma', 'external')))
            insert = "INSERT OR REPLACE INTO memory_edges VALUES (?, '', ?, '', ?, ?, ?, '', ?, '')"
            for i, confidence in enumerate((0.1, 1.0, 0.1, 0.4)):
                conn.execute(insert, (i, 'Ref', 'Signal', 'old', 'a', confidence))
            conn.execute(insert, ('b', 'abXcd', 'signal\0hidden', 'old', 'b', 0.3))
            conn.execute(insert, ('c', 'Ref', 'SIGNAL', 'old', 'c', 0.6))
            conn.commit()
            check()
            conn.execute(insert, ('b', 'after', 'NEW', 'NEW', 'b', 0.8))
            conn.execute("UPDATE memory_pages SET trust_zone='external' WHERE source_path='a'")
            conn.execute("UPDATE memory_pages SET trust_zone='protected', title='Changed' WHERE source_path='c'")
            conn.commit()
            check()
            conn.execute("UPDATE memory_edges SET target_name='after' WHERE source_path='c'")
            conn.rollback()
            check()
            conn.execute("DELETE FROM memory_edges WHERE source_path='b'")
            conn.execute("DELETE FROM memory_pages WHERE source_path='c'")
            conn.commit()
            check()

    def test_recent_reuses_only_current_order_and_observes_mtime_only_changes(self):
        vault = Vault(self.root)
        paths = ('wiki/b/b.md', 'wiki/b/n/q.md', 'wiki/a/sub/n/x.md', 'wiki/a/sub/d.md',
                 'wiki/a/a.md', 'wiki/a/z/a.md', 'wiki/a.md', 'wiki/q.md', 'wiki/sources/external.md')
        for rel in paths:
            target = self.root/rel
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_text('# Title\r\nExample.\r\n')
            os.utime(target, (100, 100))
        vault.rebuild_retrieval_index()

        def compare():
            subset = set(paths[::2])
            expected = [vault.list_recent(100), vault.list_recent(3, allowed_paths=subset)]
            memo = RecallRefreshMemo(str(self.root), include_recent=True)
            with bind_recall_refresh(memo):
                self.assertTrue(vault._ensure_fresh_retrieval_index())
                with patch('second_brain_mcp.vault_search._recent_page_times', side_effect=AssertionError):
                    self.assertEqual(vault.list_recent(100), expected[0])
                    self.assertEqual(vault.list_recent(3, allowed_paths=subset), expected[1])
                # A stale scan cannot serve the new generation. The selected
                # pages are still physically checked for live trust/title.
                memo.source_generation = -1
                with patch('second_brain_mcp.vault_search._recent_page_times', return_value=[]):
                    self.assertEqual(vault.list_recent(100), [])
            return expected[0]

        initial = compare()
        oldest = initial[-1]['path']
        os.utime(self.root/oldest, (200, 200))
        self.assertEqual(compare()[0]['path'], oldest)

    def test_recent_still_checks_selected_source_bytes(self):
        vault = Vault(self.root)
        wiki = self.root/'wiki'
        wiki.mkdir()
        path = wiki/'item.md'
        path.write_text('# Initial\n')
        vault.rebuild_retrieval_index()
        with bind_recall_refresh(RecallRefreshMemo(str(self.root), include_recent=True)):
            self.assertTrue(vault._ensure_fresh_retrieval_index())
            path.write_text('---\ntrust_zone: external\n---\n# Current\n')
            self.assertEqual(vault.list_recent(), [])
