from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from scripts import eval_semantic
from second_brain_mcp.query_cache import QueryEmbeddingCache
from second_brain_mcp.vault import Vault


class ExplicitEmbeddingClient:
    embedding_provider = "fixture"
    embedding_implementation = "lineage-test-v1"

    def embed_text(self, text: str, model: str, dimensions: int) -> list[float]:
        signal = 1.0 if "alpha" in text.casefold() else 0.5
        return ([signal] + [0.0] * dimensions)[:dimensions]


class OtherEmbeddingClient(ExplicitEmbeddingClient):
    embedding_provider = "other"


class EmbeddingLineageTests(unittest.TestCase):
    def make_root(self) -> tuple[tempfile.TemporaryDirectory[str], Path]:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        page = root / "wiki" / "concepts" / "alpha.md"
        page.parent.mkdir(parents=True)
        page.write_text("# Alpha\n\nAlpha durable semantic target.\n", encoding="utf-8")
        return temp_dir, root

    def test_query_cache_misses_across_embedding_spaces(self) -> None:
        _temp_dir, root = self.make_root()
        cache = QueryEmbeddingCache(root / "retrieval.sqlite3")
        cache.put(
            "alpha",
            "model-a",
            2,
            [1.0, 0.0],
            provider="fixture",
            space_id="fixture:model-a:2:v1",
        )

        self.assertIsNone(
            cache.get(
                "alpha",
                "model-a",
                2,
                provider="openai",
                space_id="openai:model-a:2:v1",
            )
        )
        self.assertEqual(
            cache.get(
                "alpha",
                "model-a",
                2,
                provider="fixture",
                space_id="fixture:model-a:2:v1",
            ),
            [1.0, 0.0],
        )

    def test_legacy_query_cache_rows_are_quarantined(self) -> None:
        _temp_dir, root = self.make_root()
        path = root / "retrieval.sqlite3"
        now = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(path) as conn:
            conn.execute(
                """
                CREATE TABLE query_embeddings (
                    query_hash TEXT NOT NULL,
                    model TEXT NOT NULL,
                    dimensions INTEGER NOT NULL,
                    embedding_blob BLOB NOT NULL,
                    created_at TEXT NOT NULL,
                    last_used_at TEXT NOT NULL,
                    PRIMARY KEY (query_hash, model, dimensions)
                )
                """
            )
            conn.execute(
                """
                INSERT INTO query_embeddings
                VALUES ('legacy-hash', 'model-a', 2, ?, ?, ?)
                """,
                (
                    Vault._embedding_to_blob([1.0, 0.0]),
                    now,
                    now,
                ),
            )
            QueryEmbeddingCache.ensure_schema(conn)
            lineage = conn.execute(
                "SELECT provider, space_id FROM query_embeddings"
            ).fetchone()

        self.assertEqual(lineage, ("legacy", "legacy-unknown"))
        self.assertIsNone(
            QueryEmbeddingCache(path).get(
                "alpha",
                "model-a",
                2,
                provider="openai",
                space_id="openai:model-a:2:v1",
            )
        )

    def test_document_vectors_are_scoped_to_active_lineage(self) -> None:
        _temp_dir, root = self.make_root()
        first = Vault(
            root,
            openai_enabled=True,
            openai_client=ExplicitEmbeddingClient(),
            embedding_model="model-a",
            embedding_dimensions=2,
        )
        first.reindex_embeddings()
        second = Vault(
            root,
            openai_enabled=True,
            openai_client=OtherEmbeddingClient(),
            embedding_model="model-a",
            embedding_dimensions=2,
        )

        self.assertGreater(first._valid_chunk_embedding_count(), 0)
        self.assertEqual(second._valid_chunk_embedding_count(), 0)
        status = second.embedding_status()
        self.assertEqual(status["lineage"]["provider"], "other")
        self.assertGreater(status["incompatible_cache_entries"], 0)

    def test_legacy_document_vectors_are_quarantined(self) -> None:
        _temp_dir, root = self.make_root()
        vault = Vault(
            root,
            openai_enabled=True,
            openai_client=ExplicitEmbeddingClient(),
            embedding_model="model-a",
            embedding_dimensions=2,
        )
        vault.rebuild_retrieval_index()
        path = vault._retrieval_db_path()
        with sqlite3.connect(path) as conn:
            conn.execute("ALTER TABLE chunk_embeddings RENAME TO chunk_embeddings_current")
            conn.execute(
                """
                CREATE TABLE chunk_embeddings (
                    chunk_id TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    model TEXT NOT NULL,
                    dimensions INTEGER NOT NULL,
                    embedding_blob BLOB NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (chunk_id, model, dimensions)
                )
                """
            )
            row = conn.execute(
                "SELECT chunk_id, embedding_hash FROM chunks LIMIT 1"
            ).fetchone()
            conn.execute(
                """
                INSERT INTO chunk_embeddings
                VALUES (?, ?, 'model-a', 2, ?, '2026-07-20T00:00:00+00:00')
                """,
                (row[0], row[1], vault._embedding_to_blob([1.0, 0.0])),
            )
            conn.execute("DROP TABLE chunk_embeddings_current")
            vault._ensure_retrieval_schema(conn)
            migrated = conn.execute(
                "SELECT provider, space_id FROM chunk_embeddings"
            ).fetchone()

        self.assertEqual(migrated, ("legacy", "legacy-unknown"))
        self.assertEqual(vault._valid_chunk_embedding_count(), 0)

    def test_queued_job_is_superseded_when_provider_changes(self) -> None:
        _temp_dir, root = self.make_root()
        first = Vault(
            root,
            openai_enabled=True,
            openai_client=ExplicitEmbeddingClient(),
            embedding_model="model-a",
            embedding_dimensions=2,
        )
        queued = first._enqueue_embedding_job(limit=1, reason="test")
        second = Vault(
            root,
            openai_enabled=True,
            openai_client=OtherEmbeddingClient(),
            embedding_model="model-a",
            embedding_dimensions=2,
        )

        result = second.reindex_pending_embeddings(limit=1)

        self.assertTrue(queued["queued"])
        self.assertEqual(result["superseded_jobs"], 1)
        self.assertEqual(result["lineage"]["provider"], "other")
        self.assertEqual(
            second._embedding_queue_status()["recent"][0]["status"],
            "superseded",
        )

    def test_fixture_eval_isolated_from_supplied_root_cache(self) -> None:
        _temp_dir, root = self.make_root()
        cases = root / "cases.jsonl"
        cases.write_text(
            '{"id":"alpha","query":"alpha","expected_paths":'
            '["wiki/concepts/alpha.md"],"expected_terms":["Alpha durable"]}\n',
            encoding="utf-8",
        )

        report = eval_semantic.evaluate(
            root,
            cases,
            3,
            openai_client=eval_semantic.FixtureOpenAIClient(),
        )

        self.assertFalse((root / ".second-brain-cache").exists())
        self.assertEqual(report["evaluation_mode"], "fixture")
        self.assertTrue(report["comparable"])
        self.assertEqual(
            {dataset["mode"] for dataset in report["datasets"]},
            {"fixture_fresh", "fixture_warm"},
        )
        self.assertEqual(
            len({dataset["lineage"]["space_id"] for dataset in report["datasets"]}),
            1,
        )


if __name__ == "__main__":
    unittest.main()
