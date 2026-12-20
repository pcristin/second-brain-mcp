"""Focused regression tests: embeddings."""

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class VaultEmbeddingTests(VaultTestCase):
    def test_openai_tools_require_enable_flag_and_api_key(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        old_key = os.environ.pop("OPENAI_API_KEY", None)
        self.addCleanup(lambda: os.environ.__setitem__("OPENAI_API_KEY", old_key) if old_key is not None else None)

        with self.assertRaisesRegex(ValueError, "--enable-openai"):
            Vault(root).semantic_search_wiki("alpha")
        with self.assertRaisesRegex(ValueError, "OPENAI_API_KEY"):
            Vault(root, openai_enabled=True).semantic_search_wiki("alpha")

    def test_reindex_embeddings_uses_sqlite_cache_and_invalidates_on_dimensions(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        fake = FakeOpenAIClient()
        vault = Vault(root, openai_enabled=True, openai_client=fake)

        first = vault.reindex_embeddings()
        second = vault.reindex_embeddings()
        changed = Vault(root, openai_enabled=True, openai_client=fake, embedding_dimensions=256).reindex_embeddings()

        self.assertEqual(first["updated"], 1)
        self.assertEqual(second["reused"], 1)
        self.assertEqual(changed["updated"], 1)
        self.assertEqual(fake.embedding_calls[0][1], "text-embedding-3-large")
        self.assertEqual(fake.embedding_calls[0][2], 1536)
        self.assertEqual(fake.embedding_calls[-1][2], 256)
        db_path = root / ".second-brain-cache" / "retrieval.sqlite3"
        self.assertTrue(db_path.exists())
        self.assertFalse((root / ".second-brain-cache" / "embeddings.json").exists())
        with sqlite3.connect(db_path) as conn:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(chunk_embeddings)").fetchall()]
            rows = conn.execute(
                "SELECT chunks.path, model, dimensions, length(embedding_blob) "
                "FROM chunk_embeddings JOIN chunks ON chunks.chunk_id = chunk_embeddings.chunk_id "
                "ORDER BY chunks.path, dimensions"
            ).fetchall()
        self.assertIn("embedding_blob", columns)
        self.assertNotIn("embedding_json", columns)
        self.assertEqual(rows[0][1], "text-embedding-3-large")
        self.assertEqual({row[2] for row in rows}, {1536, 256})
        self.assertEqual({row[3] for row in rows}, {1536 * 4, 256 * 4})

    def test_reindex_pending_embeddings_only_updates_missing_chunks(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        (root / "wiki" / "concepts" / "beta.md").write_text("# Beta\nBeta note.\n", encoding="utf-8")
        fake = FakeOpenAIClient()
        vault = Vault(root, openai_enabled=True, openai_client=fake)
        vault.reindex_embeddings()
        with sqlite3.connect(root / ".second-brain-cache" / "retrieval.sqlite3") as conn:
            conn.execute(
                "DELETE FROM chunk_embeddings WHERE chunk_id IN (SELECT chunk_id FROM chunks WHERE path = ?)",
                ("wiki/concepts/beta.md",),
            )
        self.assertEqual(len(fake.embedding_calls), 2)

        result = vault.reindex_pending_embeddings(limit=10)

        self.assertEqual(result["indexed"], 2)
        self.assertEqual(result["pending_before"], 1)
        self.assertEqual(result["updated"], 1)
        self.assertEqual(result["remaining"], 0)
        self.assertEqual(len(fake.embedding_calls), 3)
        self.assertEqual(fake.embedding_calls[-1][0], "Beta\nBeta\nBeta note.")

    def test_reindex_pending_embeddings_splits_oversized_page_sections(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        long_body = "\n\n".join([f"Alpha paragraph {index} " + ("detail " * 80) for index in range(40)])
        (root / "wiki" / "concepts" / "long.md").write_text(f"# Long Source\n{long_body}\n", encoding="utf-8")
        fake = LengthCheckingOpenAIClient(max_length=6500)
        vault = Vault(root, openai_enabled=True, openai_client=fake)

        result = vault.reindex_pending_embeddings(limit=20)

        self.assertGreater(result["indexed"], 1)
        self.assertEqual(result["remaining"], 0)
        self.assertGreater(len(fake.embedding_calls), 1)
        self.assertTrue(all(len(call[0]) <= 6500 for call in fake.embedding_calls))

    def test_reindex_pending_embeddings_splits_token_heavy_page_sections(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        token_heavy_text = chr(0xE000) * 4500
        (root / "wiki" / "concepts" / "token-heavy.md").write_text(
            f"# Token Heavy Source\n{token_heavy_text}\n",
            encoding="utf-8",
        )
        fake = TokenCheckingOpenAIClient(max_token_cost=7000)
        vault = Vault(root, openai_enabled=True, openai_client=fake)

        result = vault.reindex_pending_embeddings(limit=20)

        self.assertGreater(result["indexed"], 1)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["remaining"], 0)
        self.assertGreater(len(fake.embedding_calls), 1)

    def test_fallback_token_weights_preserve_multilingual_chunk_boundaries(self):
        from unittest.mock import patch
        from second_brain_mcp.chunking_service import ChunkingService
        with patch("second_brain_mcp.chunking_service.tiktoken", None):
            self.assertEqual(ChunkingService.estimate_tokens("A\n\t z"), 5)
            self.assertEqual(ChunkingService.estimate_tokens("я\u2003猫🙂"), 7)
            chunks = ChunkingService().split_text("я" * 3401)
            self.assertEqual(chunks, ["я" * 3400, "я"])

    def test_retrieval_chunk_splitter_uses_tiktoken_when_available(self):
        from second_brain_mcp.server import Vault

        class FakeEncoding:
            def encode(self, text):
                return [0] * (len(text) * 2)

        class FakeTiktoken:
            @staticmethod
            def get_encoding(name):
                self.assertEqual(name, "cl100k_base")
                return FakeEncoding()

        from unittest.mock import patch
        with patch("second_brain_mcp.chunking_service.tiktoken", FakeTiktoken):
            chunks = Vault._split_retrieval_chunk_text("a" * 4000)

        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(FakeEncoding().encode(chunk)) <= 6800 for chunk in chunks))

    def test_reindex_pending_embeddings_retries_transient_embedding_failures(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        fake = FailOnceEmbeddingOpenAIClient()
        vault = Vault(root, openai_enabled=True, openai_client=fake)

        result = vault.reindex_pending_embeddings(limit=10)

        self.assertEqual(result["updated"], 1)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["remaining"], 0)
        self.assertEqual(fake.failures_by_text["Alpha\nAlpha\nAlpha note."], 1)
        self.assertEqual(len(fake.embedding_calls), 1)

    def test_reindex_pending_embeddings_reports_failed_chunks_and_writes_successes(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        (root / "wiki" / "concepts" / "beta.md").write_text("# Beta\nBeta note.\n", encoding="utf-8")
        fake = FailingBetaEmbeddingOpenAIClient()
        vault = Vault(root, openai_enabled=True, openai_client=fake)

        result = vault.reindex_pending_embeddings(limit=10)

        self.assertEqual(result["updated"], 1)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["remaining"], 1)
        self.assertEqual(result["failures"][0]["path"], "wiki/concepts/beta.md")
        self.assertIn("embedding failure", result["failures"][0]["error"])
        self.assertNotIn("private details", result["failures"][0]["error"])
        with sqlite3.connect(root / ".second-brain-cache" / "retrieval.sqlite3") as conn:
            embedded_paths = [
                row[0]
                for row in conn.execute(
                    "SELECT chunks.path FROM chunk_embeddings JOIN chunks ON chunks.chunk_id = chunk_embeddings.chunk_id ORDER BY chunks.path"
                )
            ]
        self.assertEqual(embedded_paths, ["wiki/concepts/alpha.md"])

    def test_save_memory_auto_embeddings_enqueues_job_without_openai_call(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        old_mode = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDINGS")
        old_limit = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDING_LIMIT")
        os.environ["SECOND_BRAIN_AUTO_EMBEDDINGS"] = "openai"
        os.environ["SECOND_BRAIN_AUTO_EMBEDDING_LIMIT"] = "10"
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
        fake = FakeOpenAIClient()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=fake)

        result = vault.save_memory(title="Auto Embedding Memory", content="Alpha durable note.")

        self.assertNotIn("confirm", result)
        self.assertEqual(result["embedding_refresh"]["mode"], "openai")
        self.assertTrue(result["embedding_refresh"]["ok"])
        self.assertTrue(result["embedding_refresh"]["queued"])
        self.assertEqual(result["embedding_refresh"]["updated"], 0)
        self.assertEqual(len(fake.embedding_calls), 0)
        status = vault.embedding_status()
        self.assertEqual(status["embedding_queue"]["queued"], 1)

    def test_save_memory_auto_embeddings_sync_drains_pending_without_worker(self):
        from second_brain_mcp.server import Vault

        class WorkerDisabledVault(Vault):
            def _embedding_worker_status(self):
                return {
                    "required": True,
                    "available": True,
                    "active": False,
                    "enabled": False,
                    "unit": "second-brain-embedding-worker.timer",
                    "status": "disabled",
                }

        _temp_dir, root = self.make_root()
        old_mode = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDINGS")
        old_limit = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDING_LIMIT")
        old_sync = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDING_SYNC")
        os.environ["SECOND_BRAIN_AUTO_EMBEDDINGS"] = "openai"
        os.environ["SECOND_BRAIN_AUTO_EMBEDDING_LIMIT"] = "10"
        os.environ["SECOND_BRAIN_AUTO_EMBEDDING_SYNC"] = "1"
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
        self.addCleanup(
            lambda: os.environ.__setitem__("SECOND_BRAIN_AUTO_EMBEDDING_SYNC", old_sync)
            if old_sync is not None
            else os.environ.pop("SECOND_BRAIN_AUTO_EMBEDDING_SYNC", None)
        )
        fake = FakeOpenAIClient()
        vault = WorkerDisabledVault(root, write_enabled=True, openai_enabled=True, openai_client=fake)

        result = vault.save_memory(title="Sync Embedding Memory", content="Alpha durable note.")

        self.assertNotIn("confirm", result)
        self.assertEqual(result["embedding_refresh"]["mode"], "openai")
        self.assertTrue(result["embedding_refresh"]["ok"])
        self.assertTrue(result["embedding_refresh"]["sync"])
        self.assertGreaterEqual(result["embedding_refresh"]["updated"], 1)
        self.assertEqual(result["embedding_refresh"]["remaining"], 0)
        self.assertGreaterEqual(len(fake.embedding_calls), 1)
        status = vault.embedding_status()
        self.assertTrue(status["auto_reindex"]["enabled"])
        self.assertTrue(status["auto_reindex"]["sync_enabled"])
        self.assertEqual(status["auto_reindex"]["disabled_reason"], "")
        self.assertEqual(status["pending_embeddings"], 0)
        self.assertEqual(status["embedding_queue"]["queued"], 0)

    def test_save_memory_local_auto_embeddings_mode_is_disabled_without_local_vectors(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        old_mode = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDINGS")
        os.environ["SECOND_BRAIN_AUTO_EMBEDDINGS"] = "local"
        self.addCleanup(
            lambda: os.environ.__setitem__("SECOND_BRAIN_AUTO_EMBEDDINGS", old_mode)
            if old_mode is not None
            else os.environ.pop("SECOND_BRAIN_AUTO_EMBEDDINGS", None)
        )
        vault = Vault(root, write_enabled=True, openai_enabled=False)

        result = vault.save_memory(title="Deprecated Local Embedding Memory", content="Alpha durable note.")

        self.assertEqual(result["embedding_refresh"]["mode"], "off")
        self.assertTrue(result["embedding_refresh"]["ok"])
        self.assertEqual(result["embedding_refresh"]["skipped"], "disabled")
        vault.rebuild_retrieval_index()
        status = vault.embedding_status()
        self.assertFalse(status["openai_enabled"])
        self.assertFalse(status["auto_reindex"]["enabled"])
        self.assertFalse(status["auto_reindex"]["local_enabled"])
        self.assertEqual(status["auto_reindex"]["disabled_reason"], "mode_disabled")
        self.assertGreaterEqual(status["pending_embeddings"], 1)

    def test_explicit_local_embedding_model_is_rejected(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        old_model = os.environ.get("SECOND_BRAIN_EMBEDDING_MODEL")
        os.environ["SECOND_BRAIN_EMBEDDING_MODEL"] = "second-brain-local-hash-v1"
        self.addCleanup(
            lambda: os.environ.__setitem__("SECOND_BRAIN_EMBEDDING_MODEL", old_model)
            if old_model is not None
            else os.environ.pop("SECOND_BRAIN_EMBEDDING_MODEL", None)
        )

        with self.assertRaisesRegex(ValueError, "local embedding backend has been removed"):
            Vault(root, openai_enabled=True, openai_client=FakeOpenAIClient()).reindex_embeddings()

    def test_drain_embedding_queue_processes_enqueued_pending_job(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        old_mode = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDINGS")
        os.environ["SECOND_BRAIN_AUTO_EMBEDDINGS"] = "openai"
        self.addCleanup(
            lambda: os.environ.__setitem__("SECOND_BRAIN_AUTO_EMBEDDINGS", old_mode)
            if old_mode is not None
            else os.environ.pop("SECOND_BRAIN_AUTO_EMBEDDINGS", None)
        )
        fake = FakeOpenAIClient()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=fake)
        save_result = vault.save_memory(title="Queued Embedding Memory", content="Alpha durable note.")

        drain_result = vault.drain_embedding_queue(max_jobs=1)

        self.assertTrue(save_result["embedding_refresh"]["queued"])
        self.assertEqual(drain_result["processed"], 1)
        self.assertEqual(drain_result["jobs"][0]["status"], "done")
        self.assertGreaterEqual(drain_result["jobs"][0]["result"]["updated"], 1)
        self.assertGreaterEqual(len(fake.embedding_calls), 1)
        status = vault.embedding_status()
        self.assertEqual(status["pending_embeddings"], 0)
        self.assertEqual(status["embedding_queue"]["queued"], 0)

    def test_reindex_pending_embeddings_supersedes_queued_jobs_for_old_model(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        old_mode = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDINGS")
        os.environ["SECOND_BRAIN_AUTO_EMBEDDINGS"] = "openai"
        self.addCleanup(
            lambda: os.environ.__setitem__("SECOND_BRAIN_AUTO_EMBEDDINGS", old_mode)
            if old_mode is not None
            else os.environ.pop("SECOND_BRAIN_AUTO_EMBEDDINGS", None)
        )
        fake = FakeOpenAIClient()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=fake)
        save_result = vault.save_memory(title="Queued Old Model Memory", content="Alpha durable note.")
        self.assertTrue(save_result["embedding_refresh"]["queued"])
        self.assertEqual(vault.embedding_status()["embedding_queue"]["queued"], 1)

        changed_vault = Vault(root, openai_enabled=True, openai_client=fake, embedding_dimensions=256)
        result = changed_vault.reindex_pending_embeddings(limit=10)

        self.assertEqual(result["model"], "text-embedding-3-large")
        self.assertEqual(result["dimensions"], 256)
        self.assertEqual(result["remaining"], 0)
        self.assertEqual(result["superseded_jobs"], 1)
        status = changed_vault.embedding_status()
        self.assertEqual(status["embedding_queue"]["queued"], 0)
        self.assertEqual(status["embedding_queue"]["superseded"], 1)
        self.assertEqual(status["embedding_queue"]["recent"][0]["status"], "superseded")
        self.assertIn("active embedding model changed", status["embedding_queue"]["recent"][0]["error"])

    def test_embedding_worker_script_drains_queued_jobs(self):
        from scripts import drain_embedding_queue
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        old_mode = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDINGS")
        os.environ["SECOND_BRAIN_AUTO_EMBEDDINGS"] = "openai"
        self.addCleanup(
            lambda: os.environ.__setitem__("SECOND_BRAIN_AUTO_EMBEDDINGS", old_mode)
            if old_mode is not None
            else os.environ.pop("SECOND_BRAIN_AUTO_EMBEDDINGS", None)
        )
        fake = FakeOpenAIClient()
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=fake)
        vault.save_memory(title="Worker Embedding Memory", content="Alpha durable note.")

        result = drain_embedding_queue.drain_queue(root, max_jobs=1, openai_client=fake)

        self.assertEqual(result["processed"], 1)
        self.assertEqual(result["jobs"][0]["status"], "done")
        self.assertEqual(Vault(root, openai_enabled=True, openai_client=fake).embedding_status()["pending_embeddings"], 0)

    def test_metrics_status_records_writes_and_embedding_refreshes(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        old_mode = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDINGS")
        old_limit = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDING_LIMIT")
        os.environ["SECOND_BRAIN_AUTO_EMBEDDINGS"] = "openai"
        os.environ["SECOND_BRAIN_AUTO_EMBEDDING_LIMIT"] = "10"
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
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=FakeOpenAIClient())

        result = vault.save_memory(title="Metric Memory", content="Alpha durable note.")
        drain_result = vault.drain_embedding_queue(max_jobs=1)

        self.assertTrue(result["embedding_refresh"]["ok"])
        self.assertEqual(drain_result["processed"], 1)
        metrics = vault.metrics_status()
        self.assertEqual(metrics["writes"]["total"], 1)
        self.assertEqual(metrics["writes"]["by_type"]["query"], 1)
        self.assertEqual(metrics["embedding_reindexes"]["total"], 1)
        self.assertEqual(metrics["embedding_reindexes"]["ok"], 1)
        self.assertEqual(metrics["embedding_reindexes"]["remaining"], 0)

    def test_record_metric_is_best_effort_when_cache_path_is_unwritable(self):
        from second_brain_mcp.metrics import record_metric

        _temp_dir, root = self.make_root()
        (root / ".second-brain-cache").write_text("not a directory", encoding="utf-8")

        record_metric(root, "tool_call", tool="search_wiki", ok=True)
