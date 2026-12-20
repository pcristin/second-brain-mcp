#!/usr/bin/env python3
"""Synthetic semantic scan benchmark; no private corpus, network, or live writes."""
import hashlib
import json
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.vault import Vault
from second_brain_mcp.retrieval import embedding_to_blob


def profile() -> dict:
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        (root / "wiki").mkdir()
        vault = Vault(root, openai_enabled=False, embedding_model="fixture", embedding_dimensions=1536)
        vault.rebuild_retrieval_index()
        lineage = vault._embedding_lineage()
        vector = [1.0] + [0.01] * 1535
        blob = embedding_to_blob(vector)
        with sqlite3.connect(vault._retrieval_db_path()) as conn:
            for page in range(200):
                path, title = f"wiki/page-{page:03d}.md", f"Alpha {page}"
                (root / path).write_text(
                    f"---\ntitle: {title}\ntype: concept\nstatus: active\n---\nAlpha evidence.")
                conn.execute(
                    "INSERT INTO documents(path,title,page_type,status,privacy,content_hash,updated_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (path, title, "concept", "active", "personal", "hash", "2026-10-01"),
                )
                for ordinal in range(25):
                    chunk = f"{page:03d}-{ordinal:03d}"
                    conn.execute("INSERT INTO chunks VALUES(?,?,?,?,?,?,?)", (
                        chunk, path, ordinal, "Evidence", "Alpha evidence. " * 80, "hash", "hash"))
                    conn.execute("INSERT INTO chunk_embeddings VALUES(?,?,?,?,?,?,?,?)", (
                        chunk, "hash", lineage.provider, lineage.space_id,
                        lineage.model, lineage.dimensions, blob, "2026-10-01"))
        elapsed, hashes = [], []
        for _ in range(9):
            started = time.perf_counter()
            results = vault._semantic_results_for_embedding(vector, 20, query="alpha", refresh_index=False)
            elapsed.append(round((time.perf_counter() - started) * 1000, 3))
            hashes.append(hashlib.sha256(json.dumps(results, sort_keys=True).encode()).hexdigest())
        return {"chunks": 5000, "dimensions": 1536, "milliseconds": elapsed,
                "median_ms": statistics.median(elapsed), "hashes": sorted(set(hashes)),
                "limitations": "Synthetic single-reader scan, not provider latency or live SLO proof."}


if __name__ == "__main__":
    print(json.dumps(profile(), indent=2))
