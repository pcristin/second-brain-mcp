from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from second_brain_mcp.query_cache import QueryEmbeddingCache
from second_brain_mcp.vault import Vault


class QueryEmbeddingCacheTests(unittest.TestCase):
    def make_cache(
        self,
        *,
        capacity: int = 512,
        ttl_days: float = 30,
    ) -> tuple[tempfile.TemporaryDirectory[str], Path, QueryEmbeddingCache]:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        path = Path(temp_dir.name) / "retrieval.sqlite3"
        return temp_dir, path, QueryEmbeddingCache(path, capacity=capacity, ttl_days=ttl_days)

    def test_round_trip_normalizes_query_without_storing_raw_text(self) -> None:
        _temp_dir, path, cache = self.make_cache()
        raw_query = "  Private   Alpha Query  "

        cache.put(raw_query, "text-embedding-test", 3, [0.1, 0.2, 0.3])
        result = cache.get("private alpha query", "text-embedding-test", 3)

        self.assertEqual(len(result or []), 3)
        for actual, expected in zip(result or [], [0.1, 0.2, 0.3], strict=True):
            self.assertAlmostEqual(actual, expected, places=6)
        with sqlite3.connect(path) as conn:
            schema = conn.execute(
                "SELECT sql FROM sqlite_master WHERE name = 'query_embeddings'"
            ).fetchone()[0]
            rows = conn.execute("SELECT * FROM query_embeddings").fetchall()
        stored = f"{schema}\n{rows}".casefold()
        self.assertNotIn("private alpha query", stored)
        self.assertNotIn("raw_query", schema)

    def test_expired_entry_is_deleted_on_access(self) -> None:
        _temp_dir, path, cache = self.make_cache(ttl_days=1)
        cache.put("expired query", "model-a", 2, [0.2, 0.8])
        with sqlite3.connect(path) as conn:
            conn.execute(
                "UPDATE query_embeddings SET created_at = ?, last_used_at = ?",
                ("2000-01-01T00:00:00+00:00", "2000-01-01T00:00:00+00:00"),
            )

        result = cache.get("expired query", "model-a", 2)

        self.assertIsNone(result)
        self.assertEqual(cache.stats()["expired"], 1)
        with sqlite3.connect(path) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM query_embeddings").fetchone()[0], 0)

    def test_capacity_evicts_least_recently_used_entry(self) -> None:
        _temp_dir, path, cache = self.make_cache(capacity=2)
        cache.put("query one", "model-a", 2, [1.0, 0.0])
        cache.put("query two", "model-a", 2, [0.0, 1.0])
        with sqlite3.connect(path) as conn:
            hashes = conn.execute(
                "SELECT query_hash FROM query_embeddings ORDER BY query_hash"
            ).fetchall()
            conn.execute(
                "UPDATE query_embeddings SET last_used_at = ? WHERE query_hash = ?",
                ("2000-01-01T00:00:00+00:00", hashes[0][0]),
            )
            conn.execute(
                "UPDATE query_embeddings SET last_used_at = ? WHERE query_hash = ?",
                ("2030-01-01T00:00:00+00:00", hashes[1][0]),
            )
            oldest_hash = hashes[0][0]

        cache.put("query three", "model-a", 2, [0.5, 0.5])

        with sqlite3.connect(path) as conn:
            remaining = {
                row[0]
                for row in conn.execute("SELECT query_hash FROM query_embeddings").fetchall()
            }
        self.assertNotIn(oldest_hash, remaining)
        self.assertEqual(len(remaining), 2)
        self.assertEqual(cache.stats()["evictions"], 1)

    def test_model_and_dimension_mismatches_are_cache_misses(self) -> None:
        _temp_dir, _path, cache = self.make_cache()
        cache.put("same query", "model-a", 2, [0.25, 0.75])

        self.assertIsNone(cache.get("same query", "model-b", 2))
        self.assertIsNone(cache.get("same query", "model-a", 3))
        self.assertEqual(cache.stats()["misses"], 2)

    def test_vault_schema_initializer_preserves_query_cache_rows(self) -> None:
        _temp_dir, path, cache = self.make_cache()
        cache.put("preserve me", "model-a", 2, [0.4, 0.6])

        with sqlite3.connect(path) as conn:
            Vault._ensure_retrieval_schema(conn)

        self.assertIsNotNone(cache.get("preserve me", "model-a", 2))
        with sqlite3.connect(path) as conn:
            table = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'query_embeddings'"
            ).fetchone()
        self.assertEqual(table, ("query_embeddings",))

    def test_retrieval_rebuild_does_not_delete_query_cache_rows(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            page = root / "wiki" / "projects" / "alpha.md"
            page.parent.mkdir(parents=True)
            page.write_text("# Alpha\n\nDurable project context.\n", encoding="utf-8")
            cache = QueryEmbeddingCache(
                root / ".second-brain-cache" / "retrieval.sqlite3"
            )
            cache.put("preserve through rebuild", "model-a", 2, [0.4, 0.6])

            Vault(root).rebuild_retrieval_index()

            self.assertIsNotNone(
                cache.get("preserve through rebuild", "model-a", 2)
            )


if __name__ == "__main__":
    unittest.main()
