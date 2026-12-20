"""A verified navigation append must generate the same rows as a full rebuild."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from second_brain_mcp.chunking_service import ChunkingService
from tests.search_index_service_support import standalone_index


class NavigationAppendTests(unittest.TestCase):
    def test_verified_append_parses_only_the_affected_tail_and_matches_rebuild(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            wiki = root / 'wiki'
            wiki.mkdir()
            log = wiki / 'log.md'
            index = wiki / 'index.md'
            log.write_text('# Log\n\n' + ''.join(f'## Repeat\n\nRecurring entry {i % 2}.\n\n' for i in range(1300)))
            index.write_text('# Index\n\n## Links\n\n- [[Duplicate]]\n- [[DUPLICATE]]\n' + ''.join(f'- [[navigation-{i}|Entry {i}]]\n' for i in range(1400)))
            service = standalone_index(root)
            service.rebuild()
            with sqlite3.connect(service.context.database_path) as conn:
                conn.executescript("""
                    CREATE TABLE removed_edges(id TEXT);
                    CREATE TRIGGER graph_delete_probe AFTER DELETE ON memory_edges
                    BEGIN INSERT INTO removed_edges VALUES(OLD.edge_id); END;
                """)
            log.write_text(log.read_text() + '## Repeat\n\nRecurring entry 0.\n')
            index.write_text(index.read_text() + '- [[tail|New entry]]\n')
            visited = []
            append = ChunkingService.append
            def observed(instance, chunks, page, ordinal, heading, text, identities):
                visited.append(len(text))
                return append(instance, chunks, page, ordinal, heading, text, identities)
            from second_brain_mcp import claim_extraction
            claim_bodies = []
            extract = claim_extraction.extract_page_claims
            def observed_claims(path, text, **kwargs):
                claim_bodies.append(len(kwargs["body"]))
                return extract(path, text, **kwargs)
            with patch.object(ChunkingService, 'append', observed), patch.object(
                claim_extraction, 'extract_page_claims', observed_claims
            ):
                # The standalone fixture captures its real chunker when constructed.
                reader = standalone_index(root)
                self.assertEqual(reader.refresh_status(), 'incremental')
            self.assertLess(sum(visited), 9000)
            self.assertLess(sum(claim_bodies), 256)
            def rows():
                with sqlite3.connect(service.context.database_path) as conn:
                    return [sorted(conn.execute('SELECT * FROM ' + table).fetchall()) for table in (
                        'chunks', 'chunk_fts', 'entities', 'entity_links', 'memory_pages',
                        'memory_claims', 'memory_entities', 'entity_aliases', 'memory_edges')]
            with sqlite3.connect(service.context.database_path) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM removed_edges").fetchone(), (0,))
            appended = rows()
            service.rebuild()
            self.assertEqual(rows(), appended)

    def test_wrapped_word_that_looks_like_a_heading_uses_full_parse(self):
        from second_brain_mcp.navigation_append import _resume_point
        previous = '# Index\n## Links\n' + 'word ' * 1300 + '#display text\n'
        rows = [{"heading": "Links", "text": "#display text"}]
        self.assertIsNone(_resume_point(previous, '- [[extra]]\n', rows))
