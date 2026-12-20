"""Run a queued embedding batch and fast recall in separate vault processes."""
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
from pathlib import Path
import sys
import tempfile
from time import monotonic

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.vault import Vault
from tests.second_brain_test_support import FakeOpenAIClient


class FixtureClient(FakeOpenAIClient):
    embedding_implementation = "worker-refresh-fixture"


def vault(root):
    return Vault(root, openai_enabled=True, openai_client=FixtureClient(),
                 embedding_model="fixture", embedding_dimensions=3)


def worker(root, started, reader_ready, embedding, finish):
    class BatchClient(FixtureClient):
        def embed_text(self, *args):
            embedding.set()
            if not finish.wait(20):
                raise TimeoutError("concurrent read did not finish")
            return super().embed_text(*args)

    def publish(callback, *args, **kwargs):
        started.set()
        if not reader_ready.wait(20):
            raise TimeoutError("reader did not enter recall")
        return callback(*args, **kwargs)

    # Both paths are observed after taking the real publication lock.
    class WorkerVault(Vault):
        def _rebuild_retrieval_index(self, *args, **kwargs):
            return publish(super()._rebuild_retrieval_index, *args, **kwargs)

        def _refresh_changed_retrieval_pages(self, *args, **kwargs):
            return publish(super()._refresh_changed_retrieval_pages, *args, **kwargs)

    service = WorkerVault(root, openai_enabled=True, openai_client=BatchClient(),
                          embedding_model="fixture", embedding_dimensions=3)
    job = service.drain_embedding_queue(max_jobs=1)["jobs"][0]
    return job["status"], job["result"]


def check_read(service, expected, obsolete):
    start = monotonic()
    result = service.recall_context("Heliotrope protocol", mode="fast", limit=1)
    elapsed = round(1000 * (monotonic() - start))
    hits = result["recommended_context"]
    evidence = hits[0]["snippet"] if hits else ""
    return {"fresh": bool(hits and hits[0]["path"] == "wiki/policy.md" and expected in evidence
                          and obsolete not in evidence and not result["degraded"]),
            "wall_ms": elapsed}


def evaluate(root):
    wiki = root / "wiki"
    wiki.mkdir()
    for i in range(384):
        (wiki / f"unrelated-{i}.md").write_text(f"# Procedure {i}\nRoutine task {i}.\n")
    policy = wiki / "policy.md"
    def write(label):
        with service._canonical_mutation_lock():
            policy.write_text(f"# Heliotrope protocol\nHeliotrope protocol uses {label}.\n")
    service = vault(root)
    write("orchid")
    service.reindex_embeddings()
    write("cobalt")
    service._enqueue_embedding_job(limit=10, reason="auto_write")
    ctx = multiprocessing.get_context("spawn")
    with ctx.Manager() as manager, ProcessPoolExecutor(1, mp_context=ctx) as pool:
        started, reader_ready, embedding, finish = (manager.Event() for _ in range(4))
        future = pool.submit(worker, root, started, reader_ready, embedding, finish)
        try:
            if not started.wait(20):
                if future.done():
                    raise AssertionError(f"worker exited before publication: {future.result()}")
                raise TimeoutError("worker did not reach publication")
            reader_ready.set()
            first = check_read(service, "cobalt", "orchid")
            if not embedding.wait(20):
                raise TimeoutError("worker did not reach provider")
            write("saffron")
            second = check_read(service, "saffron", "cobalt")
        finally:
            finish.set()
        status, batch = future.result(timeout=20)
    third = check_read(service, "saffron", "cobalt")
    # The old batch finished after the second write. The new embedding must
    # still be pending and recoverable under its current content hash.
    followup = service.reindex_pending_embeddings(limit=10)
    return dict(passed=(status == "done" or status == "queued") and batch["index_refresh"] == "incremental"
                and all(r["fresh"] and r["wall_ms"] <= 1000 for r in (first, second, third))
                and followup["updated"] == 1 and followup["remaining"] == 0,
                refresh=batch["index_refresh"], batch_status=status, reads=[first, second, third],
                updated_after_race=followup["updated"], remaining=followup["remaining"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        result = evaluate(Path(tmp))
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["passed"] else 1)
