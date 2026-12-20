"""Reference append shortcuts must agree with full extraction under external edits."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tests.search_index_service_support import standalone_index


def graph_rows(database):
    with sqlite3.connect(database) as conn:
        return {name: sorted(conn.execute("SELECT * FROM " + name))
                for name in ('memory_pages', 'memory_edges', 'entity_aliases', 'memory_entities',
                             'memory_claims', 'claim_provenance')}


class NavigationGraphTests(unittest.TestCase):
    def test_appends_with_cross_page_entity_drift_claims_and_incomplete_links(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root/'wiki').mkdir()
            path = root/'wiki/log.md'
            text = '# Diary\n' + ('\n## Entry\n\nComplete.\n' * 1800)
            path.write_text(text + '[[Shared]]\n\n[[Unfinished.\n')
            index = standalone_index(root)
            index.rebuild()

            def compare():
                self.assertEqual(index.refresh_status(), 'incremental')
                incremental = graph_rows(index.context.database_path)
                index.rebuild()
                self.assertEqual(graph_rows(index.context.database_path), incremental)

            path.write_text(path.read_text() + '\n## Next\n\nBridge]] and [[Clean]].\n')
            compare()
            # Another page can overwrite global attributes of the same entity.
            with sqlite3.connect(index.context.database_path) as conn:
                conn.execute("UPDATE memory_entities SET canonical_name='wrong', protected=1 WHERE canonical_name='Shared'")
            path.write_text(path.read_text() + '\n## Next\n\nOnly [[Additional]].\n')
            compare()
            # A new spelling for an existing target changes the projected edge.
            path.write_text(path.read_text() + '\n## Next\n\nRepeated [[SHARED]].\n')
            compare()
            # Subsequent appends must rehash provenance for every prior claim.
            path.write_text(path.read_text() + '\n## Next\n\nThe user prefers apricots.\n')
            compare()
            path.write_text(path.read_text() + '\n## Next\n\nMore [[References]].\n')
            compare()
