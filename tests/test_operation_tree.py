"""Exact capture trees must retain the base and Git's native staging semantics."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from second_brain_mcp.memory_operation_git import _git
from second_brain_mcp.operation_tree import replace_tree_paths


class OperationTreeTests(unittest.TestCase):
    def test_tree_matches_full_index_with_filters_modes_and_unrelated_staging(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            def git(*args, **kwargs):
                return _git(root, *args, **kwargs).stdout
            git('init', '-q')
            git('config', 'user.name', 'Fixture')
            git('config', 'user.email', 'fixture@localhost')
            (root/'wiki').mkdir()
            (root/'wiki/note.md').write_text('original\n')
            os.chmod(root/'wiki/note.md', 0o755)
            (root/'unchanged').write_text('base\n')
            attributes = root/'wiki/.gitattributes'
            attributes.write_text('*.md text eol=lf\n')
            git('add', '.')
            git('commit', '-qm', 'base')
            base = git('rev-parse', 'HEAD').decode().strip()
            git('config', 'core.filemode', 'false')
            (root/'unchanged').write_text('unrelated staged draft\n')
            git('add', 'unchanged')
            attributes.unlink()  # Native Git consults the base index's attributes.
            os.chmod(root/'wiki/note.md', 0o644)
            (root/'wiki/note.md').write_bytes(b'changed\r\n')
            new = 'raw/memory-operations/fixture/blobs/0000-after.bin'
            (root/new).parent.mkdir(parents=True)
            (root/new).write_bytes(b'\xff\x00')
            unusual = 'wiki/uni \u03b1[0].md'
            (root/unusual).write_bytes(b'fixture\r\n')
            changed = ['wiki/note.md', new, unusual]
            index = dict(os.environ, GIT_INDEX_FILE=str(root/'full-index'))
            git('read-tree', base, env=index)
            git('--literal-pathspecs', 'add', '--force', '--', *changed, env=index)
            expected = git('write-tree', env=index).decode().strip()
            partial = dict(os.environ, GIT_INDEX_FILE=str(root/'partial-index'))
            observed = replace_tree_paths(root, base, changed, partial, _git)
            self.assertEqual(observed, expected)
            self.assertEqual(git('show', observed + ':wiki/note.md'), b'changed\n')
            self.assertEqual(git('show', ':unchanged'), b'unrelated staged draft\n')
            git('config', 'core.ignorecase', 'true')
            self.assertIsNone(replace_tree_paths(root, base, changed, partial, _git))
