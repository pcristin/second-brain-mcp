from __future__ import annotations

import hashlib
import json
import sqlite3
import struct
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from second_brain_mcp.memory_lifecycle import MemoryLifecycle
from second_brain_mcp.query_cache import QueryEmbeddingCache
from second_brain_mcp.server import Vault
from second_brain_mcp import vault_refresh
from second_brain_mcp.vault_refresh import RetrievalPageRefresher
from second_brain_mcp.vault_refresh import RecallRefreshMemo, bind_recall_refresh
from tests.recall_concurrency_support import PAGE, RecallGenerationFixture


class RecallGenerationTests(RecallGenerationFixture, unittest.TestCase):
    def make_vault(self) -> tuple[tempfile.TemporaryDirectory[str], Path, Vault]:
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        projects = root / "wiki" / "projects"
        projects.mkdir(parents=True)
        (projects / "changed.md").write_text(
            PAGE.format(title="Changed", body="Alpha original marker."),
            encoding="utf-8",
        )
        (projects / "stable.md").write_text(
            PAGE.format(title="Stable", body="Beta unchanged marker."),
            encoding="utf-8",
        )
        vault = Vault(root, embedding_model="test-model", embedding_dimensions=3)
        vault.rebuild_retrieval_index()
        return temp, root, vault

    @staticmethod
    def seed_chunk_embedding(vault: Vault, root: Path, rel_path: str) -> list[str]:
        database = root / ".second-brain-cache" / "retrieval.sqlite3"
        lineage = vault._embedding_lineage()
        with sqlite3.connect(database) as conn:
            rows = conn.execute(
                "SELECT chunk_id, embedding_hash FROM chunks WHERE path = ?",
                (rel_path,),
            ).fetchall()
            conn.executemany(
                """INSERT INTO chunk_embeddings (
                    chunk_id, content_hash, provider, space_id, model,
                    dimensions, embedding_blob, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        chunk_id,
                        content_hash,
                        lineage.provider,
                        lineage.space_id,
                        vault._embedding_model(),
                        3,
                        struct.pack("<3f", 1.0, 0.0, 0.0),
                        "2026-09-23T00:00:00+00:00",
                    )
                    for chunk_id, content_hash in rows
                ],
            )
        return [str(row[0]) for row in rows]

    def test_unchanged_recall_hashes_the_wiki_once(self) -> None:
        temp, _root, vault = self.make_vault()
        try:
            with patch.object(
                Vault,
                "_wiki_fingerprint",
                autospec=True,
                wraps=Vault._wiki_fingerprint,
            ) as fingerprint:
                vault.recall_context(
                    "alpha",
                    include_recent=False,
                    include_semantic=False,
                    include_derived_signals=True,
                )

            self.assertEqual(fingerprint.call_count, 1)
        finally:
            temp.cleanup()

    def test_shared_source_generation_tracks_only_canonical_mutations(self) -> None:
        temp, root, vault = self.make_vault()
        try:
            peer = Vault(root, embedding_model="test-model", embedding_dimensions=3)
            self.assertEqual(peer._read_wiki_source_generation(), 0)

            with vault._mutation_lock():
                pass
            vault.rebuild_retrieval_index()
            self.assertEqual(peer._read_wiki_source_generation(), 0)

            changed = root / "wiki" / "projects" / "changed.md"
            with vault._canonical_mutation_lock():
                changed.write_text(
                    PAGE.format(title="Changed", body="Zeta canonical change."),
                    encoding="utf-8",
                )
            self.assertEqual(peer._read_wiki_source_generation(), 1)
        finally:
            temp.cleanup()

    def test_recall_candidate_metadata_reuses_current_request_snapshot(self) -> None:
        temp, root, vault = self.make_vault()
        try:
            rel_path = "wiki/projects/changed.md"
            page_text = PAGE.format(title="Snapshot title", body="Snapshot content.")
            generation = vault._read_wiki_source_generation()
            memo = RecallRefreshMemo(
                root.as_posix(),
                source_generation=generation,
                index_generation="1",
                page_hashes={rel_path: hashlib.sha256(page_text.encode()).hexdigest()},
                page_texts={rel_path: page_text},
            )
            page_path = root / rel_path
            original_read_text = Path.read_text
            page_reads = []

            def record_page_read(path, *args, **kwargs):
                if path == page_path:
                    page_reads.append(path)
                return original_read_text(path, *args, **kwargs)

            with bind_recall_refresh(memo):
                with patch.object(Path, "read_text", new=record_page_read):
                    metadata = vault._recall_candidate_metadata(rel_path)

            self.assertIsNotNone(metadata)
            self.assertEqual(metadata["title"], "Snapshot title")
            self.assertEqual(page_reads, [])
        finally:
            temp.cleanup()

    def test_stale_recall_snapshot_cannot_resurrect_a_retracted_candidate(self) -> None:
        temp, root, vault = self.make_vault()
        try:
            rel_path = "wiki/projects/changed.md"
            active_text = PAGE.format(title="Changed", body="Active source text.")
            generation = vault._read_wiki_source_generation()
            memo = RecallRefreshMemo(
                root.as_posix(),
                source_generation=generation,
                index_generation="1",
                page_hashes={rel_path: hashlib.sha256(active_text.encode()).hexdigest()},
                page_texts={rel_path: active_text},
            )
            changed = root / rel_path
            with vault._canonical_mutation_lock():
                changed.write_text(
                    "---\ntitle: Changed\ntype: project\nstatus: active\n"
                    "privacy: personal\ntrust_zone: canonical\n"
                    "retracted_at: 2026-09-23T00:00:00Z\n---\n\n# Changed\n",
                    encoding="utf-8",
                )

            with bind_recall_refresh(memo):
                metadata = vault._recall_candidate_metadata(rel_path)

            self.assertIsNone(metadata)
        finally:
            temp.cleanup()

    def test_one_changed_page_refreshes_only_its_derived_rows(self) -> None:
        temp, root, vault = self.make_vault()
        try:
            database = root / ".second-brain-cache" / "retrieval.sqlite3"
            with sqlite3.connect(database) as conn:
                stable_before = conn.execute(
                    "SELECT chunk_id FROM chunks WHERE path = ? ORDER BY ordinal",
                    ("wiki/projects/stable.md",),
                ).fetchall()

            (root / "wiki" / "projects" / "changed.md").write_text(
                PAGE.format(title="Changed", body="Gamma replacement marker."),
                encoding="utf-8",
            )
            with patch.object(
                Vault,
                "_wiki_retrieval_chunks",
                autospec=True,
                wraps=Vault._wiki_retrieval_chunks,
            ) as full_page_build:
                result = vault.recall_context(
                    "gamma replacement",
                    include_recent=False,
                    include_semantic=False,
                    include_derived_signals=False,
                )

            self.assertEqual(full_page_build.call_count, 0)
            self.assertEqual(
                result["recommended_context"][0]["path"],
                "wiki/projects/changed.md",
            )
            with sqlite3.connect(database) as conn:
                changed_text = conn.execute(
                    "SELECT text FROM chunks WHERE path = ?",
                    ("wiki/projects/changed.md",),
                ).fetchall()
                stable_after = conn.execute(
                    "SELECT chunk_id FROM chunks WHERE path = ? ORDER BY ordinal",
                    ("wiki/projects/stable.md",),
                ).fetchall()

            self.assertEqual([row[0] for row in changed_text], ["Gamma replacement marker."])
            self.assertEqual(stable_after, stable_before)
        finally:
            temp.cleanup()

    def test_parallel_stale_readers_refresh_one_generation_once(self) -> None:
        temp, root, vault = self.make_vault()
        try:
            changed = root / "wiki" / "projects" / "changed.md"
            changed.write_text(
                PAGE.format(title="Changed", body="Delta generation marker."),
                encoding="utf-8",
            )

            refresh_name = (
                "_refresh_changed_retrieval_pages"
                if hasattr(vault, "_refresh_changed_retrieval_pages")
                else "rebuild_retrieval_index"
            )
            refresh = getattr(Vault, refresh_name)
            entered = threading.Event()
            release = threading.Event()
            count_lock = threading.Lock()
            calls = 0

            def blocked_refresh(instance, *args, **kwargs):
                nonlocal calls
                with count_lock:
                    calls += 1
                entered.set()
                if not release.wait(timeout=5):
                    raise TimeoutError("test refresh gate was not released")
                return refresh(instance, *args, **kwargs)

            start = threading.Barrier(4)

            def read_stale_index() -> bool:
                start.wait(timeout=5)
                return vault._ensure_fresh_retrieval_index()

            with patch.object(Vault, refresh_name, autospec=True, side_effect=blocked_refresh):
                with ThreadPoolExecutor(max_workers=4) as executor:
                    futures = [executor.submit(read_stale_index) for _ in range(4)]
                    self.assertTrue(entered.wait(timeout=5))
                    time.sleep(0.1)
                    observed_calls = calls
                    release.set()
                    results = [future.result(timeout=10) for future in futures]

            self.assertEqual(observed_calls, 1)
            self.assertEqual(calls, 1)
            self.assertEqual(results, [True, True, True, True])
        finally:
            temp.cleanup()

    def test_parallel_freshness_scans_do_not_hold_the_mutation_lock(self) -> None:
        temp, root, vault = self.make_vault()
        try:
            (root / "wiki" / "projects" / "changed.md").write_text(
                PAGE.format(title="Changed", body="Epsilon concurrent marker."),
                encoding="utf-8",
            )
            start_barrier = threading.Barrier(5)
            scan_entered = threading.Event()
            release_scan = threading.Event()
            scan_lock = threading.Lock()
            scan_calls = 0
            original_scan = RetrievalPageRefresher.scan_wiki

            def blocked_scan(instance, *args, **kwargs):
                nonlocal scan_calls
                result = original_scan(instance, *args, **kwargs)
                with scan_lock:
                    scan_calls += 1
                scan_entered.set()
                if not release_scan.wait(timeout=3):
                    raise TimeoutError("test scan gate was not released")
                return result

            def read_stale_index() -> bool:
                start_barrier.wait(timeout=3)
                return vault._ensure_fresh_retrieval_index()

            with patch.object(RetrievalPageRefresher, "scan_wiki", blocked_scan):
                with ThreadPoolExecutor(max_workers=4) as executor:
                    futures = [
                        executor.submit(read_stale_index)
                        for _ in range(4)
                    ]
                    start_barrier.wait(timeout=3)
                    self.assertTrue(scan_entered.wait(timeout=3))
                    with vault_refresh._WIKI_SCAN_FLIGHTS_LOCK:
                        joined = vault_refresh._WIKI_SCAN_FLIGHTS_LOCK.wait_for(
                            lambda: any(
                                flight.users == 4
                                for flight in vault_refresh._WIKI_SCAN_FLIGHTS.values()
                            ),
                            timeout=3,
                        )
                    release_scan.set()
                    results = [future.result(timeout=5) for future in futures]

            self.assertEqual(results, [True] * 4)
            self.assertTrue(joined)
            self.assertEqual(scan_calls, 1)
        finally:
            release_scan.set()
            temp.cleanup()

    def test_deleted_page_refresh_removes_chunks_vectors_and_claim_rows(self) -> None:
        temp, root, vault = self.make_vault()
        try:
            database = root / ".second-brain-cache" / "retrieval.sqlite3"
            target = "wiki/projects/changed.md"
            chunk_ids = self.seed_chunk_embedding(vault, root, target)
            (root / target).unlink()

            self.assertTrue(vault._ensure_fresh_retrieval_index())

            with sqlite3.connect(database) as conn:
                for table in ("documents", "chunks", "entity_links"):
                    self.assertEqual(
                        conn.execute(
                            f"SELECT count(*) FROM {table} WHERE path = ?",
                            (target,),
                        ).fetchone()[0],
                        0,
                    )
                self.assertEqual(
                    conn.execute(
                        "SELECT count(*) FROM chunk_embeddings WHERE chunk_id IN (%s)"
                        % ",".join("?" for _ in chunk_ids),
                        chunk_ids,
                    ).fetchone()[0],
                    0,
                )
            with sqlite3.connect(vault._memory_graph().database) as conn:
                self.assertEqual(
                    conn.execute(
                        "SELECT count(*) FROM memory_pages WHERE source_path = ?",
                        (target,),
                    ).fetchone()[0],
                    0,
                )
        finally:
            temp.cleanup()

    def test_retracted_page_is_not_returned_from_a_cached_semantic_candidate(self) -> None:
        temp, root, vault = self.make_vault()
        try:
            target = root / "wiki" / "projects" / "changed.md"
            target.write_text(
                PAGE.format(title="Changed", body="Needle for stale semantic result."),
                encoding="utf-8",
            )
            vault.rebuild_retrieval_index()
            db_path = root / ".second-brain-cache" / "retrieval.sqlite3"
            MemoryLifecycle(root, db_path).retract(
                "wiki/projects/changed.md",
                reason="Retracted test fixture",
                now="2026-09-23T00:00:00+00:00",
            )
            vault.rebuild_retrieval_index()

            query = "needle cached query"
            lineage = vault._embedding_lineage()
            QueryEmbeddingCache(db_path).put(
                query,
                vault._embedding_model(),
                3,
                [1.0, 0.0, 0.0],
                provider=lineage.provider,
                space_id=lineage.space_id,
            )
            stale_candidate = [
                {
                    "path": "wiki/projects/changed.md",
                    "title": "Changed",
                    "snippet": "Needle for stale semantic result.",
                    "score": 0.99,
                }
            ]
            with patch.object(
                Vault,
                "_semantic_results_for_embedding",
                autospec=True,
                return_value=stale_candidate,
            ):
                result = vault.recall_context(
                    query,
                    mode="fast",
                    include_recent=False,
                    include_derived_signals=False,
                )

            self.assertEqual(result["cache_status"], "hit")
            self.assertNotIn(
                "wiki/projects/changed.md",
                [item["path"] for item in result["recommended_context"]],
            )
            with sqlite3.connect(db_path) as conn:
                self.assertEqual(
                    conn.execute(
                        "SELECT count(*) FROM chunks WHERE path = ?",
                        ("wiki/projects/changed.md",),
                    ).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT count(*) FROM documents WHERE path = ?",
                        ("wiki/projects/changed.md",),
                    ).fetchone()[0],
                    0,
                )
            with sqlite3.connect(vault._memory_graph().database) as conn:
                self.assertEqual(
                    conn.execute(
                        "SELECT count(*) FROM memory_pages WHERE source_path = ?",
                        ("wiki/projects/changed.md",),
                    ).fetchone()[0],
                    0,
                )
        finally:
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
