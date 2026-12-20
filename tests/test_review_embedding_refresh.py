"""Review log writes must reach the deferred embedding worker."""

import os
from unittest.mock import patch

from second_brain_mcp.server import Vault
from tests.second_brain_test_support import FakeOpenAIClient, VaultTestCase


class ReviewEmbeddingRefreshTests(VaultTestCase):
    def make_vault(self):
        _temp, root = self.make_root()
        client = FakeOpenAIClient()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=client)
        with patch.dict(os.environ, {"SECOND_BRAIN_AUTO_EMBEDDINGS": "off"}):
            review = vault.append_review(title="Existing review", content="Needs a decision.")
        vault.reindex_embeddings()
        return root, vault, client, review

    def test_review_writes_queue_refresh_without_inline_rebuild_or_provider_calls(self):
        for operation in ("append", "resolve"):
            with self.subTest(operation=operation):
                root, vault, client, review = self.make_vault()
                calls_before = len(client.embedding_calls)
                with patch.dict(os.environ, {
                    "SECOND_BRAIN_AUTO_EMBEDDINGS": "openai",
                    "SECOND_BRAIN_AUTO_EMBEDDING_SYNC": "0",
                }), patch.object(Vault, "rebuild_retrieval_index", side_effect=AssertionError("inline rebuild")):
                    if operation == "append":
                        result = vault.append_review(title="New review", content="Another decision.")
                    else:
                        result = vault.resolve_review(
                            title="Existing review", resolution="Handled.", review_id=review["review_id"],
                        )

                self.assertTrue((root / result["path"]).exists())
                self.assertEqual(len(client.embedding_calls), calls_before)
                self.assertEqual(vault.embedding_status()["embedding_queue"]["queued"], 1)
                drained = vault.drain_embedding_queue(max_jobs=1)
                self.assertEqual(drained["processed"], 1)
                self.assertGreater(drained["jobs"][0]["result"]["updated"], 0)
                self.assertEqual(vault.embedding_status()["pending_embeddings"], 0)

    def test_review_writes_coalesce_refreshes_and_preserve_success_on_queue_failure(self):
        root, vault, _client, review = self.make_vault()
        with patch.dict(os.environ, {"SECOND_BRAIN_AUTO_EMBEDDINGS": "openai", "SECOND_BRAIN_AUTO_EMBEDDING_SYNC": "0"}):
            vault.append_review(title="First new review", content="Needs review.")
            vault.resolve_review(title="Existing review", resolution="Done.", review_id=review["review_id"])
        self.assertEqual(vault.embedding_status()["embedding_queue"]["queued"], 1)

        scheduling_depths = []

        def fail_after_unlock(instance):
            scheduling_depths.append(getattr(instance._mutation_local, "depth", 0))
            raise RuntimeError("queue unavailable")

        for operation in ("append", "resolve"):
            with self.subTest(operation=operation), patch.object(
                Vault, "_maybe_auto_reindex_embeddings", fail_after_unlock,
            ):
                if operation == "append":
                    result = vault.append_review(title="Queue failure review", content="Keep this write.")
                else:
                    result = vault.resolve_review(title="Queue failure review", resolution="Keep resolution.")
                self.assertTrue((root / result["path"]).exists())
        self.assertEqual(scheduling_depths, [0, 0])
        self.assertIn("Keep resolution.", (root / "reviews/resolved.md").read_text())
        import sqlite3
        with sqlite3.connect(vault._retrieval_db_path()) as conn:
            self.assertTrue(vault._retrieval_index_is_fresh(conn))

    def test_rejected_resolution_does_not_queue_refresh(self):
        _root, vault, _client, review = self.make_vault()
        with patch.dict(os.environ, {"SECOND_BRAIN_AUTO_EMBEDDINGS": "openai"}):
            with self.assertRaises(ValueError):
                vault.resolve_review(title="Wrong title", resolution="Done.", review_id=review["review_id"])
        self.assertEqual(vault.embedding_status()["embedding_queue"]["queued"], 0)

    def test_review_preserves_deferred_initial_index_build(self):
        _temp, root = self.make_root()
        client = FakeOpenAIClient()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=client)
        with patch.dict(os.environ, {
            "SECOND_BRAIN_AUTO_EMBEDDINGS": "openai",
            "SECOND_BRAIN_AUTO_EMBEDDING_SYNC": "0",
        }):
            vault.save_memory(title="First queued note", content="Unbuilt local index.")
            vault.append_review(title="Queued review", content="Also defer its index work.")
        # Queue creation initializes SQLite, but the worker owns initial indexing.
        self.assertEqual(vault.index_management.generation(), 0)
        self.assertEqual(vault.embedding_status()["embedding_queue"]["queued"], 1)
        self.assertEqual(client.embedding_calls, [])
