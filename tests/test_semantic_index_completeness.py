"""Semantic completeness uses the same eligible chunks as its retrieval index."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from second_brain_mcp.vault import Vault
from tests.second_brain_test_support import FakeOpenAIClient


class SemanticIndexCompletenessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "wiki").mkdir()
        self.client = FakeOpenAIClient()
        self.vault = Vault(self.root, openai_enabled=True, openai_client=self.client,
                           embedding_model="fixture", embedding_dimensions=3)

    def page(self, name, body, metadata=""):
        target = self.root / "wiki" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"---\ntitle: {name}\ntype: concept\nstatus: active\n{metadata}---\n{body}\n")

    def test_retracted_pages_do_not_trigger_rebuild_on_every_semantic_query(self):
        self.page("active.md", "Alpha active evidence.")
        self.page("retracted.md", "Alpha retracted evidence.", "retracted_at: 2026-10-01\n")
        self.page("sources/external.md", "Alpha external evidence.")
        self.vault.reindex_embeddings()
        generation = self.vault._retrieval_index_generation()
        self.client.embedding_calls.clear()

        for _ in range(2):
            results = self.vault.semantic_search_wiki("alpha")
            self.assertEqual([item["path"] for item in results], ["wiki/active.md"])
            self.assertEqual(self.vault._retrieval_index_generation(), generation)
        self.assertEqual(len(self.client.embedding_calls), 2)  # Query vectors only.

    def test_missing_or_hash_mismatched_embedding_is_still_repaired(self):
        self.page("active.md", "Alpha active evidence.")
        self.vault.reindex_embeddings()
        for corruption in ("DELETE FROM chunk_embeddings", "UPDATE chunk_embeddings SET content_hash='stale'"):
            with self.subTest(corruption=corruption):
                with sqlite3.connect(self.vault._retrieval_db_path()) as conn:
                    conn.execute(corruption)
                results = self.vault.semantic_search_wiki("alpha")
                self.assertEqual([item["path"] for item in results], ["wiki/active.md"])
                self.assertEqual(self.vault._valid_chunk_embedding_count(), 1)

    def test_missing_and_changed_indexes_are_rebuilt_once(self):
        self.page("active.md", "Alpha active evidence.")
        self.vault.semantic_search_wiki("alpha")
        generation = self.vault._retrieval_index_generation()
        self.assertEqual(generation, 1)
        self.page("new.md", "Beta added evidence.")
        results = self.vault.semantic_search_wiki("beta")
        self.assertEqual(results[0]["path"], "wiki/new.md")
        self.assertEqual(self.vault._retrieval_index_generation(), generation + 1)
