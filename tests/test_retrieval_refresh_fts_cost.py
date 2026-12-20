"""Bound SQLite work when refreshing a many-section page."""

import sqlite3
from unittest.mock import patch

from second_brain_mcp.server import Vault
from tests.second_brain_test_support import FakeOpenAIClient, VaultTestCase


class RetrievalRefreshFtsCostTests(VaultTestCase):
    def test_large_page_refresh_avoids_repeated_fts_scans_and_preserves_other_pages(self):
        _temp, root = self.make_root()
        wiki = root / "wiki"
        wiki.mkdir(parents=True, exist_ok=True)
        log = wiki / "log.md"
        sections = 250
        log.write_text("# Log\n" + "".join(f"\n## Entry {i}\n\nOriginal marker {i}.\n" for i in range(sections)))
        stable = wiki / "stable.md"
        stable.write_text("# Stable\n\nUnchanged marker.\n")
        client = FakeOpenAIClient()
        vault = Vault(root, openai_enabled=True, openai_client=client)
        vault.reindex_embeddings()
        database = vault._retrieval_db_path()
        with sqlite3.connect(database) as conn:
            embeddings_before = conn.execute("SELECT * FROM chunk_embeddings ORDER BY chunk_id").fetchall()
            stable_before = conn.execute("SELECT rowid, * FROM chunk_fts WHERE title='Stable'").fetchall()
        log.write_text(log.read_text() + "\n## New entry\n\nReplacement marker.\n")

        instructions = 0
        connect = sqlite3.connect

        def count_work():
            nonlocal instructions
            instructions += 1000
            return 0

        def measured_connection(*args, **kwargs):
            conn = connect(*args, **kwargs)
            conn.set_progress_handler(count_work, 1000)
            return conn

        with patch("second_brain_mcp.vault_refresh.sqlite3.connect", measured_connection):
            self.assertTrue(vault._ensure_fresh_retrieval_index())

        with connect(database) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM chunk_fts").fetchone()[0], sections + 2)
            self.assertEqual(conn.execute("SELECT rowid, * FROM chunk_fts WHERE title='Stable'").fetchall(), stable_before)
            self.assertEqual(conn.execute("SELECT * FROM chunk_embeddings ORDER BY chunk_id").fetchall(), embeddings_before)
            self.assertEqual(conn.execute("SELECT count(*) FROM chunk_fts WHERE chunk_fts MATCH 'Replacement'").fetchone()[0], 1)
        self.assertLess(instructions, 200_000, "refresh performed repeated FTS scans")

        log.unlink()
        self.assertTrue(vault._ensure_fresh_retrieval_index())
        with connect(database) as conn:
            self.assertEqual(conn.execute("SELECT rowid, * FROM chunk_fts").fetchall(), stable_before)
