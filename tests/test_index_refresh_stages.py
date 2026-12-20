"""Freshness costs and projections after out-of-band edits."""
import json
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from second_brain_mcp.recall_diagnostics import capture_recall_diagnostics
from second_brain_mcp.security_audit import AUDIT_REL, append_security_event
from tests.search_index_service_support import standalone_index


class IndexRefreshStageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.index = standalone_index(self.root)
        self.wiki = self.root / 'wiki'
        self.wiki.mkdir()
        self.page = self.wiki / 'a.md'
        self.page.write_text('# Example\n## First\nAlpha.\n## Tail\nBravo.\n')
        (self.wiki / 'z.md').write_text('# Another\nSentinel.')
        self.index.rebuild()

    def test_external_edit_with_same_size_and_mtime_records_scan_wait_and_update(self):
        before = self.page.stat()
        self.page.write_text(self.page.read_text().replace('Bravo', 'Delta'))
        os.utime(self.page, ns=(before.st_atime_ns, before.st_mtime_ns))
        with capture_recall_diagnostics() as trace:
            self.assertEqual(self.index.refresh_status(), 'incremental')
        local = {e['step']: e['duration_ms'] for e in trace.snapshot() if 'step' in e}
        append_security_event(self.root, 'tool_call', local_steps_ms=local)
        stored = json.loads((self.root / AUDIT_REL).read_text())['local_steps_ms']
        self.assertTrue({'freshness_scan', 'freshness_wait', 'freshness_update'} <= stored.keys(), stored)
        with sqlite3.connect(self.index.context.database_path) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM chunk_fts WHERE chunk_fts MATCH 'Delta'").fetchone(), (1,))

    def test_appended_section_preserves_preexisting_chunk_fts_rows(self):
        def first_row():
            with sqlite3.connect(self.index.context.database_path) as conn:
                return conn.execute("SELECT rowid, * FROM chunk_fts WHERE chunk_fts MATCH 'Alpha'").fetchone()
        original = first_row()
        self.page.write_text(self.page.read_text() + '## New\nCharlie.\n')
        self.assertEqual(self.index.refresh_status(), 'incremental')
        self.assertEqual(first_row(), original)

    def test_changed_page_metadata_reindexes_matching_chunk_id(self):
        self.page.write_text('---\nvalid_until: 2020-03-01\n---\n' + self.page.read_text())
        self.assertEqual(self.index.refresh_status(), 'incremental')
        with sqlite3.connect(self.index.context.database_path) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM chunk_fts WHERE chunk_fts MATCH 'expired'").fetchone(), (2,))

    def test_multi_page_graph_update_is_published_together(self):
        from second_brain_mcp.claim_extraction import extract_page_intelligence
        def hashes():
            with sqlite3.connect(self.index.context.database_path) as conn:
                return dict(conn.execute("SELECT source_path, content_hash FROM memory_pages"))
        before = hashes()
        for path in self.wiki.iterdir():
            path.write_text(path.read_text() + "\nA new detail.")
        def fail_second(path, text):
            if path == "wiki/z.md":
                raise ValueError("invalid graph input")
            return extract_page_intelligence(path, text)
        with patch("second_brain_mcp.vault_refresh.extract_page_intelligence", fail_second):
            self.assertFalse(self.index.ensure_fresh())
        self.assertEqual(hashes(), before)
        with sqlite3.connect(self.index.context.database_path) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM chunk_fts WHERE chunk_fts MATCH 'detail'").fetchone(), (0,))
