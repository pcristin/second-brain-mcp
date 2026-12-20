from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from second_brain_mcp.server import Vault
from second_brain_mcp.vault_refresh import RetrievalPageRefresher
from tests.recall_concurrency_support import PAGE, RecallGenerationFixture


class RecallMutationConcurrencyTests(RecallGenerationFixture, unittest.TestCase):
    def test_unchanged_index_can_be_read_while_background_mutation_lock_is_held(self):
        temp, root, holder = self.make_vault()
        try:
            reader = Vault(root, embedding_model="test-model", embedding_dimensions=3)
            with ThreadPoolExecutor(max_workers=1) as executor:
                with holder._mutation_lock():
                    future = executor.submit(reader._ensure_fresh_retrieval_index)
                    try:
                        fresh_while_held = future.result(timeout=1)
                    except TimeoutError:
                        fresh_while_held = False
                self.assertTrue(future.result(timeout=5))
            self.assertTrue(fresh_while_held, "unchanged index waited for an unrelated writer")
            result = reader.recall_context("alpha", include_recent=False)
            self.assertTrue(result["recommended_context"])
        finally:
            temp.cleanup()

    def test_index_rebuild_state_change_during_scan_is_revalidated(self):
        temp, root, vault = self.make_vault()
        try:
            original_scan = RetrievalPageRefresher.scan_wiki
            changed = False
            def mark_rebuild_started(refresher, *args):
                nonlocal changed
                result = original_scan(refresher, *args)
                if not changed:
                    changed = True
                    with sqlite3.connect(vault._retrieval_db_path()) as conn:
                        conn.execute("UPDATE index_metadata SET value='updating' WHERE key='refresh_state'")
                return result
            with patch.object(RetrievalPageRefresher, "scan_wiki", mark_rebuild_started):
                self.assertTrue(vault._ensure_fresh_retrieval_index())
            with sqlite3.connect(vault._retrieval_db_path()) as conn:
                state = conn.execute("SELECT value FROM index_metadata WHERE key='refresh_state'").fetchone()[0]
            self.assertEqual(state, "ready", "freshness accepted an index being rebuilt")
        finally:
            temp.cleanup()

    def test_separate_vault_refresh_waits_for_root_wide_mutation_lock(self) -> None:
        temp, root, first_vault = self.make_vault()
        try:
            changed = root / "wiki" / "projects" / "changed.md"
            changed.write_text(
                PAGE.format(title="Changed", body="Separate instance refresh marker."),
                encoding="utf-8",
            )
            second_vault = Vault(root, embedding_model="test-model", embedding_dimensions=3)
            scan_finished = threading.Event()
            lock_attempted = threading.Event()
            apply_entered = threading.Event()
            original_lock = Vault._mutation_lock
            original_scan = RetrievalPageRefresher.scan_wiki
            original_refresh = Vault._refresh_changed_retrieval_pages
            original_rebuild = Vault.rebuild_retrieval_index

            def observe_lock(instance):
                if instance is second_vault:
                    lock_attempted.set()
                return original_lock(instance)

            def observe_scan(instance, *args, **kwargs):
                result = original_scan(instance, *args, **kwargs)
                if instance.context.memory_graph == second_vault._memory_graph:
                    scan_finished.set()
                return result

            def observe_refresh(instance, *args, **kwargs):
                apply_entered.set()
                return original_refresh(instance, *args, **kwargs)

            def observe_rebuild(instance, *args, **kwargs):
                apply_entered.set()
                return original_rebuild(instance, *args, **kwargs)

            with ThreadPoolExecutor(max_workers=1) as executor:
                with (
                    patch.object(Vault, "_mutation_lock", observe_lock),
                    patch.object(RetrievalPageRefresher, "scan_wiki", observe_scan),
                    patch.object(
                        Vault,
                        "_refresh_changed_retrieval_pages",
                        observe_refresh,
                    ),
                    patch.object(
                        Vault,
                        "rebuild_retrieval_index",
                        observe_rebuild,
                    ),
                ):
                    with first_vault._mutation_lock():
                        future = executor.submit(second_vault._ensure_fresh_retrieval_index)
                        self.assertTrue(scan_finished.wait(timeout=3))
                        attempted_while_held = lock_attempted.wait(timeout=1)
                        applied_while_held = apply_entered.is_set()
                    self.assertTrue(future.result(timeout=5))
            self.assertTrue(attempted_while_held)
            self.assertFalse(applied_while_held)
            self.assertTrue(apply_entered.is_set())
        finally:
            temp.cleanup()

    def test_mutation_during_freshness_scan_is_revalidated_before_publish(self) -> None:
        temp, root, vault = self.make_vault()
        try:
            page_path = root / "wiki" / "projects" / "changed.md"
            page_path.write_text(
                PAGE.format(title="Changed", body="A new active revision."),
                encoding="utf-8",
            )
            writer_vault = Vault(root, embedding_model="test-model", embedding_dimensions=3)
            initial_source_generation = writer_vault._read_wiki_source_generation()
            stale_scan_ready = threading.Event()
            release_scan = threading.Event()
            mutation_finished = threading.Event()
            original_scan = RetrievalPageRefresher.scan_wiki
            scan_lock = threading.Lock()
            scan_count = 0

            def paused_scan(instance, *args, **kwargs):
                nonlocal scan_count
                result = original_scan(instance, *args, **kwargs)
                with scan_lock:
                    scan_count += 1
                    first_scan = scan_count == 1
                if first_scan:
                    stale_scan_ready.set()
                    if not release_scan.wait(timeout=3):
                        raise TimeoutError("test scan gate was not released")
                return result

            retracted = (
                "---\ntitle: Changed\ntype: project\nstatus: retracted\n"
                "retracted_at: 2026-09-23T00:00:00Z\n---\n\n# Changed\n\n"
                "This page is retracted.\n"
            )

            def retract_page() -> None:
                with writer_vault._canonical_mutation_lock():
                    page_path.write_text(retracted, encoding="utf-8")
                mutation_finished.set()

            with patch.object(RetrievalPageRefresher, "scan_wiki", paused_scan):
                with ThreadPoolExecutor(max_workers=2) as executor:
                    freshness = executor.submit(vault._ensure_fresh_retrieval_index)
                    self.assertTrue(stale_scan_ready.wait(timeout=2))
                    mutation = executor.submit(retract_page)
                    mutation_visible_during_scan = mutation_finished.wait(timeout=0.25)
                    release_scan.set()
                    self.assertTrue(freshness.result(timeout=5))
                    mutation.result(timeout=5)

            database = root / ".second-brain-cache" / "retrieval.sqlite3"
            with sqlite3.connect(database) as conn:
                documents = conn.execute(
                    "SELECT COUNT(*) FROM documents WHERE path = ?",
                    ("wiki/projects/changed.md",),
                ).fetchone()[0]
                manifest_row = conn.execute(
                    "SELECT value FROM index_metadata WHERE key = 'wiki_page_hashes'"
                ).fetchone()
            manifest = json.loads(manifest_row[0])
            self.assertTrue(mutation_visible_during_scan)
            self.assertEqual(
                writer_vault._read_wiki_source_generation(),
                initial_source_generation + 1,
            )
            self.assertEqual(documents, 0)
            self.assertEqual(
                manifest["wiki/projects/changed.md"],
                hashlib.sha256(retracted.encode("utf-8")).hexdigest(),
            )
        finally:
            release_scan.set()
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
