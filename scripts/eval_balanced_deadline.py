#!/usr/bin/env python3
"""Exercise balanced recall with many taxonomy matches and a deterministic provider."""
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from second_brain_mcp import memory_taxonomy
from second_brain_mcp.vault import Vault
from tests.second_brain_test_support import RerankingOpenAIClient


def evaluate():
    preferred = "wiki/recipe-001.md"
    provider = RerankingOpenAIClient({preferred: 1.0})
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        wiki = root / "wiki"
        wiki.mkdir()
        for index in range(160):
            (wiki / f"recipe-{index:03}.md").write_text(
                '---\ntitle: Clay pot\ntype: concept\nscope: kitchen\n'
                'categories_json: ["recipes"]\n---\nClay pot instructions.\n',
                encoding="utf-8",
            )
        vault = Vault(root, openai_enabled=True, openai_client=provider,
                      embedding_model="fixture", embedding_dimensions=3)
        vault.reindex_embeddings()
        samples = []
        for scenario, query in (("warm", "recipes"), ("warm", "крутые рецепты"),
                                ("first_read_after_write", "recipes")):
            if scenario == "first_read_after_write":
                # A canonical save updates the index and the append-only log. Exercise
                # the real incremental refresh on the next public recall.
                (wiki / "index.md").write_text(
                    "# Index\n" + "\n".join(f"- [[entry-{i:05}]] project decision" for i in range(4500))
                    + "\n", encoding="utf-8")
                (wiki / "log.md").write_text(
                    "# Log\n" + "".join(f"## Update {i}\nProject change entry.\n" for i in range(1600)),
                    encoding="utf-8")
            before = len(provider.rerank_calls)
            with patch.object(memory_taxonomy, "catalog_matches",
                              wraps=memory_taxonomy.catalog_matches) as catalog:
                result = vault.recall_context(query, mode="balanced", limit=3, include_recent=False)
            hits = result["recommended_context"]
            samples.append({
                "scenario": scenario, "query": query, "catalog_scans": catalog.call_count,
                "provider_calls": len(provider.rerank_calls) - before,
                "mode": result["mode_used"], "rerank_status": result["rerank_status"],
                "degraded_reasons": result["degraded_reasons"],
                "timings_ms": result["stage_timings_ms"],
                "preferred_first": bool(hits and hits[0]["path"] == preferred),
                "taxonomy_preserved": bool(hits and all("taxonomy" in hit["rank_signals"] for hit in hits)),
            })
    # Catalog work is bounded per request even on unusually fast test machines.
    passed = all(s["catalog_scans"] <= 12 and s["mode"] == "balanced"
                 and s["rerank_status"] == "succeeded" and s["provider_calls"] == 1
                 and s["preferred_first"] and s["taxonomy_preserved"]
                 and not s["degraded_reasons"] for s in samples)
    return {"passed": passed, "matching_pages": 160, "samples": samples}


if __name__ == "__main__":
    report = evaluate()
    print(json.dumps(report, indent=2))
    sys.exit(0 if report["passed"] else 1)
