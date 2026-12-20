"""Semantic recall excludes source vectors before truncation and avoids blob sorting."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from second_brain_mcp.vault import Vault
from tests.second_brain_test_support import FakeOpenAIClient


class RecallSemanticScanTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for path, body in [("wiki/alpha.md", "Alpha canonical evidence."),
                           ("wiki/sources/external.md", "Alpha external article.")]:
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"---\ntitle: Alpha\ntype: concept\nstatus: active\n---\n{body}\n")
        self.vault = Vault(self.root, openai_enabled=True, openai_client=FakeOpenAIClient(),
                           embedding_model="fixture", embedding_dimensions=3)
        self.vault.reindex_embeddings()

    def test_external_source_vectors_do_not_consume_default_recall_candidates(self):
        with patch.object(Vault, "_embedding_from_blob", wraps=Vault._embedding_from_blob) as decode:
            results = self.vault._semantic_results_for_embedding([1., 0., 0.], 10, query="alpha")
        self.assertEqual([item["path"] for item in results], ["wiki/alpha.md"])
        self.assertEqual(decode.call_count, 1)

    def test_vector_query_does_not_materialize_a_temporary_blob_sort(self):
        queries = []
        connect = sqlite3.connect

        def traced_connect(*args, **kwargs):
            conn = connect(*args, **kwargs)
            conn.set_trace_callback(queries.append)
            return conn

        with patch("sqlite3.connect", side_effect=traced_connect):
            self.vault._semantic_results_for_embedding([1., 0., 0.], 10, query="alpha")
        scans = [query for query in queries if "SELECT" in query and "embedding_blob" in query]
        self.assertTrue(scans)
        with connect(self.vault._retrieval_db_path()) as conn:
            plans = [row[3] for query in scans for row in conn.execute("EXPLAIN QUERY PLAN " + query)]
        self.assertFalse(any("TEMP B-TREE" in detail for detail in plans), plans)

    def test_equal_similarity_uses_first_chunk_even_with_reversed_index_scan(self):
        with sqlite3.connect(self.vault._retrieval_db_path()) as conn:
            row = conn.execute("SELECT chunk_id, embedding_hash FROM chunks WHERE path='wiki/alpha.md'").fetchone()
            conn.execute("UPDATE chunks SET ordinal=1, heading='Later', text='Later passage' WHERE chunk_id=?", (row[0],))
            conn.execute("INSERT INTO chunks SELECT 'zz-first', path, 0, 'First', 'First passage', content_hash, embedding_hash FROM chunks WHERE chunk_id=?", (row[0],))
            conn.execute("INSERT INTO chunk_embeddings SELECT 'zz-first', content_hash, provider, space_id, model, dimensions, embedding_blob, updated_at FROM chunk_embeddings WHERE chunk_id=?", (row[0],))
        results = self.vault._semantic_results_for_embedding([1., 0., 0.], 10, query="alpha", refresh_index=False)
        canonical = next(item for item in results if item["path"] == "wiki/alpha.md")
        self.assertEqual(canonical["snippet"], "First\nFirst passage")

    def test_scoring_releases_sqlite_read_lock_before_vector_work(self):
        (self.root / "wiki/beta.md").write_text("# Beta\nBeta evidence.")
        self.vault.reindex_embeddings()
        similarity = Vault._cosine_similarity

        def score_with_writer(*args, **kwargs):
            with sqlite3.connect(self.vault._retrieval_db_path(), timeout=0.01) as conn:
                conn.execute("UPDATE index_metadata SET value=value WHERE key='index_generation'")
            return similarity(*args, **kwargs)

        with patch.object(Vault, "_cosine_similarity", side_effect=score_with_writer):
            results = self.vault._semantic_results_for_embedding([1., 0., 0.], 10, query="alpha")
        self.assertEqual(results[0]["path"], "wiki/alpha.md")
