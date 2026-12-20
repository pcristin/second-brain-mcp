"""Replay a taxonomy write across a balanced rerank with a spent retry budget."""
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
from time import sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.embeddings import OpenAIHttpClient
from second_brain_mcp.vault import Vault
from second_brain_mcp.vault_recall import RecallService
from tests.second_brain_test_support import FakeOpenAIClient


class FixtureProvider(OpenAIHttpClient):
    embed_text = FakeOpenAIClient.embed_text

    def __init__(self, on_call):
        super().__init__("fixture")
        self.on_call = on_call
        self.embedding_calls = []
        self.requests = []

    def _post_json(self, url, payload, **kwargs):
        items = json.loads(payload["messages"][1]["content"])["candidates"]
        self.requests.append(items)
        self.on_call(items)
        scores = {item["id"]: .6 for item in items}
        return {"choices": [{"message": {"content": json.dumps(scores)}}]}


def evaluate(root):
    wiki = root / "wiki"
    wiki.mkdir()
    for i, body in enumerate(("restore backup archives", "restore configuration", "backup procedure")):
        (wiki / f"{i}.md").write_text(f"---\nscope: operations\n---\n# Procedure {i}\n{body}\n")
    note = wiki / "capture.md"
    note.write_text("---\nscope: isolated\n---\n# Capture\nPending classification.\n")

    def classify(_):
        with vault._canonical_mutation_lock():
            note.write_text(note.read_text().replace("scope: isolated", 'scope: isolated\ntags_json: ["backup"]'))
        sleep(.4)

    provider = FixtureProvider(classify)
    vault = Vault(root, openai_enabled=True, openai_client=provider,
                  embedding_model="fixture", embedding_dimensions=3)
    vault.reindex_embeddings()
    context = vault.recall.context
    passes = []

    def rank(*args):
        ranked = context.rank_signals(*args)
        passes.append([dict(row) for row in ranked["_ranked_context"]])
        return ranked

    # Give the first attempt room above the normal 1.5 s floor. Once the
    # first response arrives, the retry has less than that floor remaining.
    reader = RecallService(replace(context, rank_signals=rank, target_seconds=1.8))
    result = reader.recall_context("restore backup", mode="balanced", limit=2, include_recent=False, scope="operations")
    returned = result["recommended_context"]
    fresh = {row["path"]: row for row in passes[-1]}
    changed = len(passes) == 2 and passes[0] != passes[1]
    checks = {
        "fresh_local_ranking_changed": changed,
        "one_provider_call": len(provider.requests) == 1,
        "reranked": not result["degraded"] and result["rerank_status"] == "succeeded",
        "fresh_evidence": bool(returned) and all(row["lexical_score"] == fresh[row["path"]]["lexical_score"]
                                                for row in returned),
    }
    return dict(passed=all(checks.values()), checks=checks, reasons=result["degraded_reasons"],
                passes=len(passes), attempts=result["rerank_attempts"], stages=result["stage_timings_ms"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        outcome = evaluate(Path(tmp))
    print(json.dumps(outcome, indent=2))
    sys.exit(0 if outcome["passed"] else 1)
