"""Regression probes for concurrent vector scoring and a write during reranking."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
from threading import Barrier
from time import monotonic
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.vault import Vault
from tests.second_brain_test_support import RerankingOpenAIClient


def evaluate(root):
    wiki = root / "wiki"
    wiki.mkdir()
    for i in range(128):
        word = "Alpha" if i % 2 == 0 else "Beta"
        (wiki / f"{i:03}.md").write_text(f"# {word} {i}\n{word} procedure {i}.\n")
    note = wiki / "triage.md"
    note.write_text("# Newly saved log\nAwaiting classification.\n")
    provider = RerankingOpenAIClient({})
    vault = Vault(root, openai_enabled=True, openai_client=provider,
                  embedding_model="fixture", embedding_dimensions=512)
    vault.reindex_embeddings()
    start = Barrier(2)

    def read(word):
        start.wait(timeout=5)
        started = monotonic()
        result = vault.recall_context(word, mode="balanced", include_recent=False, limit=2)
        return result, round((monotonic() - started) * 1000)

    with patch.object(Vault, "_embedding_from_blob", wraps=Vault._embedding_from_blob) as decoder:
        with ThreadPoolExecutor(2) as workers:
            pair, durations = zip(*workers.map(read, ["Alpha", "Beta"]))
        decoded = decoder.call_count
    concurrent = {
        "coherent_hits": all(r["recommended_context"] and word in r["recommended_context"][0]["title"]
                             for r, word in zip(pair, ["Alpha", "Beta"])),
        "reranked": all(not r["degraded"] and r["rerank_status"] == "succeeded" for r in pair),
        "scalar_chunk_decodes": decoded, "wall_ms": durations,
    }
    rerank = provider.rerank_results
    def classify_during_rerank(query, candidates, model):
        with vault._canonical_mutation_lock():
            note.write_text('---\ncategories_json: ["technology"]\n---\n# Newly saved log\nClassified.\n')
        return rerank(query, candidates, model)

    before = len(provider.rerank_calls)
    with patch.object(provider, "rerank_results", side_effect=classify_during_rerank):
        after = vault.recall_context("Alpha", mode="balanced", limit=2, include_recent=False)
    post_write = {"degraded": after["degraded"], "reasons": after["degraded_reasons"],
                  "hits": len(after["recommended_context"]), "rerank_status": after["rerank_status"],
                  "provider_calls": len(provider.rerank_calls) - before}
    # Retracting a returned candidate during provider work must invalidate its
    # old ranking even if the query and the other candidates are unchanged.
    removed = set()
    def retract_once(query, candidates, model):
        if not removed:
            path = candidates[0]["path"]
            removed.add(path)
            with vault._canonical_mutation_lock():
                page = root / path
                page.write_text("---\nretracted_at: 2026-01-01\n---\n" + page.read_text())
        return rerank(query, candidates, model)
    with patch.object(provider, "rerank_results", side_effect=retract_once):
        fresh = vault.recall_context("Alpha", mode="balanced", limit=2, include_recent=False)
    current = {hit["path"] for field in ("recommended_context", "related_context", "recent_context")
               for hit in fresh[field]}
    safe = bool(removed and current and not current.intersection(removed))
    return {"concurrent": concurrent, "post_write": post_write, "retraction_reflected": safe,
            "passed": (concurrent["coherent_hits"] and concurrent["reranked"] and decoded < 32 and max(durations) <= 5000
                       and not post_write["degraded"] and post_write["hits"] == 2
                       and post_write["provider_calls"] == 1 and post_write["rerank_status"] == "succeeded" and safe)}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        result = evaluate(Path(tmp))
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["passed"] else 1)
