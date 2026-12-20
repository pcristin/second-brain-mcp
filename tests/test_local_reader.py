import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from second_brain_mcp import local_reader as reader
from second_brain_mcp.retrieval import fts_query


class LocalReader(unittest.TestCase):
    def test_abbreviated_revision_lookup_finds_long_hash_only_for_bare_identifiers(self):
        with sqlite3.connect(":memory:") as conn:
            conn.execute("CREATE VIRTUAL TABLE notes USING fts5(body)")
            conn.execute("INSERT INTO notes VALUES ('Commit 38daf7c1120df0fe release 45123577')")
            def hits(q):
                return conn.execute("SELECT count(*) FROM notes WHERE notes MATCH ?", (fts_query(q),)).fetchone()[0]
            self.assertEqual(1, hits("38DAF7C"))
            self.assertEqual(0, hits("38daf"))
            self.assertEqual(0, hits("4512357"))
            self.assertEqual(0, hits("unknown 38daf7c"))

    def test_bad_assets_cannot_load(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "tokenizer.json").write_text("{}")
            (root / "model_quantized.onnx").write_bytes(b"corrupt")
            with patch.dict(os.environ, SECOND_BRAIN_LOCAL_READER_DIR=td):
                self.assertIsNone(reader.predict("What value?", "Value 54."))

    def test_bad_assets_cannot_be_installed(self):
        from scripts.install_local_reranker import install
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for filename in reader.FILES:
                (root / filename).write_bytes(b"wrong")
            with self.assertRaises(ValueError):
                install(root / "fresh", root, assets=reader)
            self.assertFalse((root / "fresh").exists())
