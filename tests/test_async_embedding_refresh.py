"""Focused regression tests for deferred embedding refresh."""

import hashlib
import os
import subprocess
from unittest.mock import patch

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class _RaisingEmbeddingClient:
    def __init__(self):
        self.calls = 0

    def embed_text(self, text, model, dimensions):
        self.calls += 1
        raise AssertionError("deferred refresh must not call the provider")


class AsyncEmbeddingRefreshTests(VaultTestCase):
    def enable_auto_embeddings(self, *, limit=None):
        old_mode = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDINGS")
        old_limit = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDING_LIMIT")
        os.environ["SECOND_BRAIN_AUTO_EMBEDDINGS"] = "openai"
        if limit is not None:
            os.environ["SECOND_BRAIN_AUTO_EMBEDDING_LIMIT"] = str(limit)
        self.addCleanup(
            lambda: os.environ.__setitem__("SECOND_BRAIN_AUTO_EMBEDDINGS", old_mode)
            if old_mode is not None
            else os.environ.pop("SECOND_BRAIN_AUTO_EMBEDDINGS", None)
        )
        self.addCleanup(
            lambda: os.environ.__setitem__("SECOND_BRAIN_AUTO_EMBEDDING_LIMIT", old_limit)
            if old_limit is not None
            else os.environ.pop("SECOND_BRAIN_AUTO_EMBEDDING_LIMIT", None)
        )

    def test_async_write_queueing_defers_retrieval_rebuild(self):
        from second_brain_mcp.server import Vault

        class RebuildSpyVault(Vault):
            rebuild_calls = 0

            def rebuild_retrieval_index(self):
                self.rebuild_calls += 1
                return super().rebuild_retrieval_index()

        self.enable_auto_embeddings()
        _temp_dir, root = self.make_root()
        vault = RebuildSpyVault(
            root,
            write_enabled=True,
            openai_enabled=True,
            openai_client=FakeOpenAIClient(),
        )

        result = vault.save_memory(
            title="Deferred Refresh",
            content="Alpha durable note.",
        )

        self.assertEqual(vault.rebuild_calls, 0)
        self.assertTrue(result["embedding_refresh"]["queued"])
        self.assertEqual(result["embedding_refresh"]["index_refresh"], "deferred")

    def test_async_write_queueing_coalesces_queued_lineage_job(self):
        from second_brain_mcp.server import Vault

        self.enable_auto_embeddings()
        _temp_dir, root = self.make_root()
        vault = Vault(
            root,
            write_enabled=True,
            openai_enabled=True,
            openai_client=FakeOpenAIClient(),
        )

        first = vault.save_memory(
            title="First Deferred Refresh",
            content="Alpha durable note.",
        )
        second = vault.save_memory(
            title="Second Deferred Refresh",
            content="Beta durable note.",
        )

        self.assertFalse(first["embedding_refresh"]["coalesced"])
        self.assertTrue(second["embedding_refresh"]["coalesced"])
        self.assertEqual(
            first["embedding_refresh"]["job_id"],
            second["embedding_refresh"]["job_id"],
        )
        self.assertEqual(vault.embedding_status()["embedding_queue"]["queued"], 1)

    def test_async_write_during_running_job_queues_follow_up(self):
        from second_brain_mcp.server import Vault

        self.enable_auto_embeddings()
        _temp_dir, root = self.make_root()
        vault = Vault(
            root,
            write_enabled=True,
            openai_enabled=True,
            openai_client=FakeOpenAIClient(),
        )
        first = vault.save_memory(
            title="Running Refresh",
            content="Alpha durable note.",
        )
        db_path = root / ".second-brain-cache" / "retrieval.sqlite3"
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                "UPDATE embedding_jobs SET status = 'running' WHERE id = ?",
                (first["embedding_refresh"]["job_id"],),
            )

        second = vault.save_memory(
            title="Follow Up Refresh",
            content="Beta durable note.",
        )

        self.assertFalse(second["embedding_refresh"]["coalesced"])
        self.assertNotEqual(
            first["embedding_refresh"]["job_id"],
            second["embedding_refresh"]["job_id"],
        )
        queue = vault.embedding_status()["embedding_queue"]
        self.assertEqual(queue["running"], 1)
        self.assertEqual(queue["queued"], 1)

    def test_reindex_pending_skips_rebuild_when_index_is_fresh(self):
        from second_brain_mcp.server import Vault

        class RebuildSpyVault(Vault):
            rebuild_calls = 0

            def rebuild_retrieval_index(self):
                self.rebuild_calls += 1
                return super().rebuild_retrieval_index()

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text(
            "# Alpha\nAlpha note.\n",
            encoding="utf-8",
        )
        fake = FakeOpenAIClient()
        vault = RebuildSpyVault(root, openai_enabled=True, openai_client=fake)
        vault.reindex_embeddings()
        vault.rebuild_calls = 0
        embedding_calls = len(fake.embedding_calls)

        result = vault.reindex_pending_embeddings(limit=10)

        self.assertEqual(result["index_refresh"], "fresh")
        self.assertEqual(vault.rebuild_calls, 0)
        self.assertEqual(result["pending_before"], 0)
        self.assertEqual(len(fake.embedding_calls), embedding_calls)

    def test_reindex_pending_patches_stale_index(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text(
            "# Alpha\nAlpha note.\n",
            encoding="utf-8",
        )
        fake = FakeOpenAIClient()
        vault = Vault(root, openai_enabled=True, openai_client=fake)
        vault.reindex_embeddings()
        (root / "wiki" / "concepts" / "beta.md").write_text(
            "# Beta\nBeta note.\n",
            encoding="utf-8",
        )

        result = vault.reindex_pending_embeddings(limit=10)

        self.assertEqual(result["index_refresh"], "incremental")
        self.assertEqual(result["updated"], 1)
        self.assertEqual(result["remaining"], 0)

    def test_worker_defers_repeated_source_changes_without_full_rebuild(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.vault_refresh import RetrievalPageRefresher

        _temp_dir, root = self.make_root()
        page = root / "wiki" / "alpha.md"
        page.write_text("# Alpha\nOld evidence.\n")
        vault = Vault(root, openai_enabled=True, openai_client=FakeOpenAIClient())
        vault.reindex_embeddings()
        page.write_text("# Alpha\nNew evidence.\n")
        vault._enqueue_embedding_job(limit=10, reason="auto_write")
        with patch.object(RetrievalPageRefresher, "changed_pages_still_match", return_value=False), \
             patch.object(Vault, "rebuild_retrieval_index", side_effect=AssertionError("unexpected rebuild")):
            job = vault.drain_embedding_queue(max_jobs=1)["jobs"][0]
        self.assertEqual(job["status"], "retry_wait")

    def test_pending_batch_rebuilds_missing_or_incompatible_index(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "alpha.md").write_text("# Alpha\nCurrent evidence.\n")
        vault = Vault(root, openai_enabled=True, openai_client=FakeOpenAIClient())
        initial = vault.reindex_pending_embeddings(limit=10)
        self.assertEqual(initial["index_refresh"], "rebuilt")
        with sqlite3.connect(vault._retrieval_db_path()) as conn:
            conn.execute("UPDATE index_metadata SET value='obsolete' WHERE key='retrieval_policy_version'")
        recovered = vault.reindex_pending_embeddings(limit=10)
        self.assertEqual(recovered["index_refresh"], "rebuilt")
        with sqlite3.connect(vault._retrieval_db_path()) as conn:
            self.assertTrue(vault._retrieval_index_is_fresh(conn))

    def test_worker_keeps_job_queued_until_all_batches_finish(self):
        from second_brain_mcp.server import Vault

        self.enable_auto_embeddings(limit=1)
        _temp_dir, root = self.make_root()
        vault = Vault(
            root,
            write_enabled=True,
            openai_enabled=True,
            openai_client=FakeOpenAIClient(),
        )
        vault.save_memory(title="First Batch", content="Alpha durable note.")
        vault.save_memory(title="Second Batch", content="Beta durable note.")

        first = vault.drain_embedding_queue(max_jobs=1)

        self.assertEqual(first["jobs"][0]["status"], "queued")
        self.assertGreater(first["jobs"][0]["result"]["remaining"], 0)
        self.assertEqual(first["queue"]["queued"], 1)

        final = first
        for _attempt in range(20):
            final = vault.drain_embedding_queue(max_jobs=1)
            if final["jobs"][0]["status"] == "done":
                break

        self.assertEqual(final["jobs"][0]["status"], "done")
        self.assertEqual(final["jobs"][0]["result"]["remaining"], 0)
        self.assertEqual(final["queue"]["queued"], 0)

    def test_running_batch_hands_remaining_work_to_queued_follow_up(self):
        from second_brain_mcp.server import Vault

        class WriteDuringEmbeddingClient(FakeOpenAIClient):
            callback = None

            def embed_text(self, text, model, dimensions):
                callback, self.callback = self.callback, None
                if callback is not None:
                    callback()
                return super().embed_text(text, model, dimensions)

        self.enable_auto_embeddings(limit=1)
        _temp_dir, root = self.make_root()
        client = WriteDuringEmbeddingClient()
        vault = Vault(
            root,
            write_enabled=True,
            openai_enabled=True,
            openai_client=client,
        )
        first = vault.save_memory(
            title="Initial Running Batch",
            content="Alpha durable note.",
        )
        client.callback = lambda: vault.save_memory(
            title="Write During Running Batch",
            content="Beta durable note.",
        )

        drained = vault.drain_embedding_queue(max_jobs=1)

        self.assertEqual(drained["processed"], 1)
        self.assertEqual(drained["jobs"][0]["status"], "done")
        self.assertGreater(drained["jobs"][0]["result"]["remaining"], 0)
        self.assertIn(
            "continuation_job_id",
            drained["jobs"][0]["result"],
        )
        self.assertEqual(drained["queue"]["running"], 0)
        self.assertEqual(drained["queue"]["queued"], 1)
        self.assertNotEqual(
            first["embedding_refresh"]["job_id"],
            drained["jobs"][0]["result"]["continuation_job_id"],
        )

    def test_update_refresh_retry_coalesces_after_committed_hook_failure(self):
        from second_brain_mcp.server import Vault

        self.enable_async_auto_embeddings()
        _temp_dir, root, page, update_args = self.make_update_vault(Vault)
        client = _RaisingEmbeddingClient()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=client)

        with patch.object(
            type(vault),
            "_maybe_auto_reindex_embeddings",
            autospec=True,
            side_effect=RuntimeError("temporary refresh enqueue failure"),
        ) as refresh:
            applied = vault.update_memory(**update_args)

        self.assertEqual(applied["outcome"], "applied")
        self.assertNotIn("embedding_refresh", applied)
        refresh.assert_called_once_with(vault)
        self.assertEqual(vault.embedding_status()["embedding_queue"]["queued"], 0)

        replayed = vault.update_memory(**update_args)
        self.assertEqual(replayed["outcome"], "already_applied")
        self.assertEqual(vault.embedding_status()["embedding_queue"]["queued"], 1)
        replayed_again = vault.update_memory(**update_args)
        self.assertEqual(replayed_again["outcome"], "already_applied")
        self.assertEqual(vault.embedding_status()["embedding_queue"]["queued"], 1)
        self.assertEqual(client.calls, 0)

        conflict_args = {**update_args, "content": "Different content."}
        updated_page = page.read_bytes()
        original_refresh = type(vault)._maybe_auto_reindex_embeddings
        with patch.object(
            type(vault), "_maybe_auto_reindex_embeddings", autospec=True,
            side_effect=original_refresh,
        ) as conflict_refresh:
            conflicted = vault.update_memory(**conflict_args)
        self.assertEqual(conflicted["outcome"], "conflict")
        conflict_refresh.assert_not_called()
        self.assertEqual(page.read_bytes(), updated_page)
        self.assertEqual(client.calls, 0)

    def test_successful_update_and_replay_queue_one_deferred_refresh(self):
        from second_brain_mcp.server import Vault

        self.enable_async_auto_embeddings()
        _temp_dir, root, _page, update_args = self.make_update_vault(Vault)
        client = _RaisingEmbeddingClient()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=client)

        applied = vault.update_memory(**update_args)
        replayed = vault.update_memory(**update_args)

        self.assertEqual(applied["outcome"], "applied")
        self.assertNotIn("embedding_refresh", applied)
        self.assertEqual(replayed["outcome"], "already_applied")
        self.assertNotIn("embedding_refresh", replayed)
        self.assertEqual(vault.embedding_status()["embedding_queue"]["queued"], 1)
        self.assertEqual(client.calls, 0)

    def test_undo_queues_refresh_after_committed_inverse_operation(self):
        from second_brain_mcp.server import Vault

        self.set_auto_embedding_mode("off")
        _temp_dir, root, _page, update_args = self.make_update_vault(Vault)
        client = _RaisingEmbeddingClient()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=client)
        applied = vault.update_memory(**update_args)
        self.assertEqual(applied["outcome"], "applied")
        self.assertEqual(vault.embedding_status()["embedding_queue"]["queued"], 0)

        self.enable_async_auto_embeddings()
        undone = vault.undo_memory_operation(
            operation_id=update_args["operation_id"],
            undo_id=update_args["operation_id"] + "-undo",
            reason="Undo the test update.",
        )

        self.assertEqual(undone["outcome"], "applied")
        self.assertNotIn("embedding_refresh", undone)
        self.assertEqual(vault.embedding_status()["embedding_queue"]["queued"], 1)
        self.assertEqual(client.calls, 0)

    def test_garden_queues_once_after_successful_batch_and_not_on_conflict(self):
        from second_brain_mcp.server import Vault

        self.enable_async_auto_embeddings()
        _temp_dir, root = self.make_root()
        (root / "reviews").mkdir()
        (root / "reviews" / "inbox.md").write_text("# Review Inbox\n\n", encoding="utf-8")
        ideas = root / "wiki" / "ideas"
        ideas.mkdir()
        for name in ("archive-first", "archive-second"):
            (ideas / f"{name}.md").write_text(
                "---\n"
                f"title: {name}\n"
                "type: idea\n"
                "scope: atlas\n"
                "status: done\n"
                "privacy: personal\n"
                "trust_zone: canonical\n"
                "---\n\n"
                "Completed durable Atlas detail.\n",
                encoding="utf-8",
            )
        self.init_git(root)
        client = _RaisingEmbeddingClient()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=client)
        proposals = vault.garden_memory(scope="atlas", limit=5)["proposals"]
        self.assertEqual(len(proposals), 2)

        forged = {**proposals[0], "after": "forged content"}
        original_refresh = type(vault)._maybe_auto_reindex_embeddings
        with patch.object(
            type(vault), "_maybe_auto_reindex_embeddings", autospec=True,
            side_effect=original_refresh,
        ) as conflict_refresh:
            conflicted = vault.apply_gardening(
                proposals=[forged], operation_id="garden-auto-conflict"
            )
        self.assertEqual(conflicted["items"][0]["outcome"], "conflict")
        conflict_refresh.assert_not_called()
        self.assertEqual(vault.embedding_status()["embedding_queue"]["queued"], 0)

        with patch.object(
            type(vault), "_maybe_auto_reindex_embeddings", autospec=True,
            side_effect=RuntimeError("temporary refresh enqueue failure"),
        ) as refresh:
            applied = vault.apply_gardening(
                proposals=proposals, operation_id="garden-auto-success"
            )
        self.assertEqual([item["outcome"] for item in applied["items"]], ["applied", "applied"])
        self.assertNotIn("embedding_refresh", applied)
        refresh.assert_called_once_with(vault)
        self.assertEqual(vault.embedding_status()["embedding_queue"]["queued"], 0)

        with patch.object(
            type(vault), "_maybe_auto_reindex_embeddings", autospec=True,
            side_effect=original_refresh,
        ) as retry_refresh:
            replayed = vault.apply_gardening(
                proposals=proposals, operation_id="garden-auto-success"
            )
        self.assertEqual(
            [item["outcome"] for item in replayed["items"]],
            ["already_applied", "already_applied"],
        )
        retry_refresh.assert_called_once_with(vault)
        self.assertEqual(vault.embedding_status()["embedding_queue"]["queued"], 1)
        self.assertEqual(client.calls, 0)

    def enable_async_auto_embeddings(self):
        self.enable_auto_embeddings(limit=25)
        old_sync = os.environ.pop("SECOND_BRAIN_AUTO_EMBEDDING_SYNC", None)

        def restore_sync():
            if old_sync is None:
                os.environ.pop("SECOND_BRAIN_AUTO_EMBEDDING_SYNC", None)
            else:
                os.environ["SECOND_BRAIN_AUTO_EMBEDDING_SYNC"] = old_sync

        self.addCleanup(restore_sync)

    def set_auto_embedding_mode(self, mode):
        old_mode = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDINGS")
        os.environ["SECOND_BRAIN_AUTO_EMBEDDINGS"] = mode
        self.addCleanup(
            lambda: os.environ.__setitem__("SECOND_BRAIN_AUTO_EMBEDDINGS", old_mode)
            if old_mode is not None
            else os.environ.pop("SECOND_BRAIN_AUTO_EMBEDDINGS", None)
        )

    def make_update_vault(self, vault_type):
        _temp_dir, root = self.make_root()
        page = root / "wiki" / "topic.md"
        before = (
            b"---\ntitle: Topic\ntype: idea\nscope: atlas\n"
            b"privacy: personal\ntrust_zone: canonical\n---\n\nOldmarker.\n"
        )
        page.write_bytes(before)
        self.init_git(root)
        args = {
            "operation_id": "embedding-update",
            "previous_paths": ["wiki/topic.md"],
            "expected_hashes": {"wiki/topic.md": hashlib.sha256(before).hexdigest()},
            "title": "Updated Topic",
            "content": "New durable content.",
            "reason": "The topic changed.",
            "scope": "atlas",
            "effective_at": "2026-09-24",
        }
        return _temp_dir, root, page, args

    def init_git(self, root):
        commands = (
            ["git", "init", "-q", "--initial-branch=main"],
            ["git", "config", "user.name", "Embedding Refresh Test"],
            ["git", "config", "user.email", "embedding-refresh@example.invalid"],
            ["git", "add", "-A"],
            ["git", "commit", "-q", "-m", "seed embedding refresh fixture"],
        )
        for command in commands:
            subprocess.run(command, cwd=root, check=True, capture_output=True)
