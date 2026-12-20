from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from second_brain_mcp.server import Vault
from second_brain_mcp.vault_refresh import RetrievalPageRefresher


PAGE = """---
title: Mutable
type: project
status: active
privacy: personal
trust_zone: canonical
---

# Mutable

Captured active text for the rebuild race.
"""


class DirectRebuildConcurrencyTests(unittest.TestCase):
    def test_rebuild_without_a_wiki_tree_publishes_an_empty_ready_index(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vault = Vault(root, embedding_model="test-model", embedding_dimensions=3)

            result = vault.rebuild_retrieval_index()

            self.assertEqual(result["documents"], 0)
            self.assertEqual(result["chunks"], 0)
            self.assertTrue(vault._ensure_fresh_retrieval_index())
            with sqlite3.connect(vault._retrieval_db_path()) as conn:
                metadata = dict(
                    conn.execute("SELECT key, value FROM index_metadata").fetchall()
                )
            self.assertEqual(metadata["wiki_page_hashes"], "{}")
            self.assertEqual(metadata["refresh_state"], "ready")

    def test_forced_rebuild_holds_one_source_snapshot_through_publication(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            page_path = root / "wiki" / "projects" / "mutable.md"
            page_path.parent.mkdir(parents=True)
            page_path.write_text(PAGE, encoding="utf-8")
            rebuilding_vault = Vault(
                root,
                embedding_model="test-model",
                embedding_dimensions=3,
            )
            rebuilding_vault.rebuild_retrieval_index()
            writer_vault = Vault(
                root,
                embedding_model="test-model",
                embedding_dimensions=3,
                write_enabled=True,
            )
            database = root / ".second-brain-cache" / "retrieval.sqlite3"
            with sqlite3.connect(database) as conn:
                initial_generation = int(
                    conn.execute(
                        "SELECT value FROM index_metadata WHERE key = 'index_generation'"
                    ).fetchone()[0]
                )

            scan_entered = threading.Event()
            release_scan = threading.Event()
            writer_started = threading.Event()
            writer_finished = threading.Event()
            parsed_snapshots: list[tuple[str, str]] = []
            original_scan = RetrievalPageRefresher.scan_wiki
            original_parse = RetrievalPageRefresher.parse_page

            def pause_rebuild_scan(refresher, *args, **kwargs):
                snapshot = original_scan(refresher, *args, **kwargs)
                if refresher.context.memory_graph == rebuilding_vault._memory_graph:
                    scan_entered.set()
                    if not release_scan.wait(timeout=5):
                        raise TimeoutError("test rebuild scan gate was not released")
                return snapshot

            def record_parsed_snapshot(refresher, rel_path, text):
                if refresher.context.memory_graph == rebuilding_vault._memory_graph:
                    parsed_snapshots.append((rel_path, text))
                return original_parse(refresher, rel_path, text)

            def retract_page() -> None:
                writer_started.set()
                try:
                    writer_vault.retract_memory(
                        "wiki/projects/mutable.md",
                        reason="exercise forced rebuild serialization",
                    )
                finally:
                    writer_finished.set()

            with ThreadPoolExecutor(max_workers=2) as executor:
                with (
                    patch.object(
                        RetrievalPageRefresher,
                        "scan_wiki",
                        pause_rebuild_scan,
                    ),
                    patch.object(
                        RetrievalPageRefresher,
                        "parse_page",
                        record_parsed_snapshot,
                    ),
                    patch.object(
                        Vault,
                        "_wiki_retrieval_chunks",
                        side_effect=AssertionError(
                            "full rebuild reread wiki outside its captured snapshot"
                        ),
                    ) as reread_chunks,
                ):
                    rebuild = executor.submit(rebuilding_vault.rebuild_retrieval_index)
                    self.assertTrue(scan_entered.wait(timeout=3))
                    writer = executor.submit(retract_page)
                    self.assertTrue(writer_started.wait(timeout=3))
                    try:
                        writer_completed_while_rebuild_paused = writer_finished.wait(
                            timeout=0.25
                        )
                    finally:
                        release_scan.set()
                    rebuild.result(timeout=8)
                    writer.result(timeout=8)

                self.assertFalse(writer_completed_while_rebuild_paused)
                self.assertEqual(reread_chunks.call_count, 0)

            self.assertIn(
                ("wiki/projects/mutable.md", PAGE),
                parsed_snapshots,
            )
            current_text = page_path.read_text(encoding="utf-8")
            with sqlite3.connect(database) as conn:
                row_counts = {
                    table: conn.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE path = ?",
                        ("wiki/projects/mutable.md",),
                    ).fetchone()[0]
                    for table in ("documents", "chunks")
                }
                metadata = dict(
                    conn.execute("SELECT key, value FROM index_metadata").fetchall()
                )

            self.assertEqual(row_counts, {"documents": 0, "chunks": 0})
            self.assertEqual(
                json.loads(metadata["wiki_page_hashes"])["wiki/projects/mutable.md"],
                hashlib.sha256(current_text.encode("utf-8")).hexdigest(),
            )
            self.assertEqual(int(metadata["index_generation"]), initial_generation + 2)
            self.assertEqual(metadata["refresh_state"], "ready")
            self.assertEqual(rebuilding_vault._read_wiki_source_generation(), 1)


if __name__ == "__main__":
    unittest.main()
