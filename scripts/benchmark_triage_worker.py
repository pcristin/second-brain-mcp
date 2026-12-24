"""Measure one resident worker maintenance batch with no provider or user vault."""
import argparse
import json
import os
from pathlib import Path
import resource
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.triage_worker import TriageWorker
from second_brain_mcp.vault import Vault


def cpu_seconds():
    child = resource.getrusage(resource.RUSAGE_CHILDREN)
    return time.process_time() + child.ru_utime + child.ru_stime


def seed(root, pages):
    notes = root / "wiki" / "notes"
    notes.mkdir(parents=True)
    for i in range(pages):
        path = notes / f"{i:06}.md"
        path.write_text(
            f"---\ntitle: Note {i}\ntype: decision\nprivacy: personal\nscope: plot-{i % 25}\n---\n"
            f"Use the triangular markers in row {i}.\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "wiki"], ["-c", "user.name=Fixture",
                 "-c", "user.email=test@example.invalid", "commit", "-qm", "seed"]):
        subprocess.run(["git", *args], cwd=root, check=True)


def measure(root, pages, rounds):
    seed(root, pages)
    config = TriageConfig(enabled=True, mode="preview")
    vault = Vault(root, write_enabled=True, openai_enabled=False, triage_config=config)
    store = TriageStore(root)
    worker = TriageWorker(vault, store, None, config)

    def maintenance():
        # Use the same populated cursor window for each comparison.
        store.set_state("worker_reconcile_cursor", "")
        start, cpu = time.perf_counter(), cpu_seconds()
        worker._reconcile()
        return (time.perf_counter() - start) * 1000, (cpu_seconds() - cpu) * 1000

    cold = maintenance()
    with store.transaction() as db:
        if db.execute("UPDATE jobs SET state='completed' WHERE state='ready'").rowcount != 25:
            raise RuntimeError("Expected one batch of 25 synthetic jobs")
    times = [maintenance() for _ in range(rounds)]
    if len(store.jobs()) != 25 or len(store.jobs("completed")) != 25:
        raise RuntimeError("Unchanged inputs queued additional jobs")
    cpu = cpu_seconds()
    for _ in range(rounds * 5):
        if worker._admit_jobs(4):
            raise RuntimeError("Unexpected runnable job")
    polls = (cpu_seconds() - cpu) * 1000 / rounds
    return {"pages": pages, "rounds": rounds, "batch": 25, "cold_wall_ms": round(cold[0], 2),
            "cold_cpu_ms": round(cold[1], 2), "warm_wall_ms": round(statistics.median(t[0] for t in times), 2),
            "warm_cpu_ms": round(statistics.median(t[1] for t in times), 2),
            "five_idle_polls_cpu_ms": round(polls, 2)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", type=int, default=2000)
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    if args.pages < 25 or args.rounds < 1:
        parser.error("Use at least 25 pages and one round")
    with TemporaryDirectory() as directory:
        # Keep Git operations pinned to the disposable fixture.
        for name in list(os.environ):
            if name.startswith("GIT_"):
                del os.environ[name]
        os.environ.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        print(json.dumps(measure(Path(directory), args.pages, args.rounds)))
