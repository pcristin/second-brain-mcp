"""Run the frozen retrieval workload in disposable workspaces. No real vault input."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import random
import re
import statistics
import subprocess
import sys
import tempfile
import time

from scripts.build_retrieval_corpus import frozen_files
from scripts.longmemeval_corpus import SHA256, add_history, histories
from .client import Client, ENGINES, AdapterError
from .metrics import SEED, score
from .protocol import CPU_MODEL, PROTOCOL, settings_for
from .report import case_digest, render, summary
from .tools import provenance


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SUITES = {"smoke": (1, 100, "development"), "development": (2, 1000, "development"),
          "held-out": (2, 1000, "held_out")}


def dataset(name):
    if name not in SUITES:
        raise ValueError("unknown Markdown suite")
    version, size, split = SUITES[name]
    files = frozen_files(size, version=version)
    docs = {k.removeprefix("snapshot/"): data for k, data in files.items() if k.startswith("snapshot/")}
    labels = {row["id"]: row for row in map(json.loads, files["judgments.jsonl"].splitlines())}
    cases = [dict(labels[q["id"]], **q) for q in map(json.loads, files[f"{split}.jsonl"].splitlines())]
    manifest = files["manifest.json"]
    return docs, cases, {"snapshot_sha256": json.loads(manifest)["snapshot_sha256"],
                         "corpus_manifest_sha256": sha256(manifest).hexdigest()}


def rotate(items, n):
    offset = n % len(items)
    return items[offset:] + items[:offset]


def tokens(text):
    return dict.fromkeys(re.findall(r"[^\W_]{3,}", text.casefold()))


def frequencies(documents):
    return Counter(token for raw in documents for token in tokens(raw.decode()))


def keyword_query(query, counts):
    words = [word for word in tokens(query) if counts[word]]
    rare = sorted(words, key=counts.__getitem__)[:2]
    return " ".join(word for word in words if word in rare) or query


def orders(queries, engines, repeats):
    for rep in range(repeats):
        queue = list(queries)
        random.Random(SEED + rep).shuffle(queue)
        for i, case in enumerate(queue):
            yield rep, case, rotate(engines, rep + i)


def tree_hash(files):
    digest = sha256()
    for file in sorted(files):
        digest.update(str(file.relative_to(ROOT)).encode() + b"\0" + sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def add_query(digest, case):
    digest.update(json.dumps([case["id"], case["query"]], separators=(",", ":")).encode() + b"\n")


def host_info():
    try:
        lines = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace").splitlines()
        cpu = next((line.partition(":")[2].strip() for line in lines if line.startswith("model name")), None)
        # Some processors report "w/ Graphics". Keep a readable model
        # and omit unfamiliar strings instead of exporting path-like data.
        cpu = " ".join((cpu or "").split()).replace(" w/ ", " with ")
        if not re.fullmatch(CPU_MODEL, cpu):
            cpu = None
    except OSError:
        cpu = None
    try:
        cores = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cores = os.cpu_count()
    try:
        page_size, pages = os.sysconf("SC_PAGE_SIZE"), os.sysconf("SC_PHYS_PAGES")
        ram = page_size * pages // 1048576 if min(page_size, pages) > 0 else None
    except (AttributeError, OSError, ValueError):
        ram = None
    return {"cpu": cpu, "cores": cores, "ram_mib": ram}


def local_info(tools=None):
    runtime = [*(ROOT / "second_brain_mcp").rglob("*.py"), ROOT / "uv.lock", ROOT / "pyproject.toml"]
    harness = [*HERE.glob("*.py"), *(HERE / "adapters").glob("*.py"), *(HERE / "adapters").glob("*.mjs"),
               HERE / "reproduce.sh", HERE / "tools/install", HERE / "tools/provenance.py",
               *(ROOT / "scripts" / name for name in
                 ("retrieval_metrics.py", "build_retrieval_corpus.py", "longmemeval_corpus.py"))]
    commit = subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"], capture_output=True, text=True)
    dirty = subprocess.run(["git", "-C", ROOT, "status", "--porcelain"], capture_output=True)
    return {
        **host_info(), "os": platform.system(),
        "kernel": platform.release(), "platform": platform.machine(), "python": platform.python_version(),
        "runtime_sha256": tree_hash(runtime), "harness_sha256": tree_hash(harness),
        "revision": commit.stdout.strip() if not commit.returncode else None,
        "dirty": bool(dirty.stdout) if not dirty.returncode else None,
        "peer_install": provenance.verify(tools) if tools else None,
    }


def observation(case, client, rep):
    hits, error, ms = client.search(case["query"])
    return score(case, client.engine, rep, ms, hits, error=error)


def record_md(suite, engines, tools, scratch, repeats, emit, settings):
    corpus, cases, digests = dataset(suite)
    if settings["query_style"] == "keywords":
        start = time.perf_counter()
        counts = frequencies(corpus.values())
        cases = [dict(q, query=keyword_query(q["query"], counts)) for q in cases]
        prep_ms = round((time.perf_counter() - start) * 1000, 4)
    else:
        prep_ms = 0
    query_digest = sha256()
    for case in cases:
        add_query(query_digest, case)
    digests["query_sha256"] = query_digest.hexdigest()
    # Use a development title for a fixed cold-start and wiring check,
    # including on held-out runs. Never select a probe from a test question.
    _, dev, _ = dataset("development") if suite == "held-out" else (corpus, cases, digests)
    target = next(q["expected_paths"][0] for q in dev if q["category"] == "exact")
    title = corpus[target].decode().splitlines()[0].removeprefix("# ")
    costs = {}
    with ExitStack() as stack:
        clients = {name: stack.enter_context(Client(name, scratch, corpus, tools)) for name in engines}
        for name, client in clients.items():
            costs[name] = client.prepare(restart=True)
            costs[name]["shared_query_preparation_ms"] = prep_ms
            hits, error, ms = client.search(title)
            if error or not hits or hits[0]["path"] != target:
                raise AdapterError("positive control failed")
            negative, error, _ = client.search("zzqnonsensecontrolxqz")
            if error or negative:
                raise AdapterError("negative control failed")
            if client.inspect() != costs[name]["index_sha256"]:
                raise AdapterError("index changed at restart")
            costs[name]["cold_ms"] = ms
        for rep, case, order in orders(cases, engines, repeats):
            for name in order:
                emit(observation(case, clients[name], rep))
        for name, client in clients.items():
            costs[name]["edit_ms"] = client.edit_probe() if client.process else None
    for name, client in clients.items():
        costs[name]["peak_kib"] = client.peak_kib
    return len(cases), digests, costs


def record_histories(source, engines, tools, scratch, emit):
    # A new process, home, project, database and context for every question.
    # These are one-shot searches. Never report them as warmed repetitions.
    records = {name: [] for name in engines}
    indexes = {name: sha256() for name in engines}
    support = defaultdict(set)
    digest = sha256()
    query_digest = sha256()
    count = 0
    for i, (docs, case) in enumerate(histories(source)):
        add_history(digest, case["id"], docs)
        add_query(query_digest, case)
        # Ignore the generated date heading, retain roles and every byte
        # of dialogue. A shared distractor never connects two questions.
        for path in case["expected_paths"]:
            _, separator, text = docs[path].partition(b"\n\n")
            if not separator or not text:
                raise ValueError("invalid session body")
            support[sha256(text).digest()].add(case["id"])
        count += 1
        for name in rotate(engines, i):
            with Client(name, scratch, docs, tools) as client:
                cost = client.prepare(restart=False)
                emit(observation(case, client, 0))
            indexes[name].update(f"{case['id']} {cost['index_sha256']}\n".encode())
            records[name].append(dict(cost, peak_kib=client.peak_kib))
        if (i + 1) % 10 == 0:
            print(f"Verified {i + 1} of 500 isolated histories", file=sys.stderr, flush=True)
    costs = {}
    for name, samples in records.items():
        costs[name] = {k: statistics.median(s[k] for s in samples)
                       for k in ("startup_ms", "index_ms", "auxiliary_bytes")}
        if len({(s["version"], s["runtime"]) for s in samples}) != 1:
            raise ValueError("adapter version changed during experiment")
        costs[name].update(peak_kib=max(s["peak_kib"] for s in samples), version=samples[0]["version"],
                           runtime=samples[0]["runtime"], index_sha256=indexes[name].hexdigest(),
                           documents=sum(s["documents"] for s in samples))
    # Only opaque question IDs travel. A pair can share multiple sessions.
    shared = sorted(sorted(group) for group in support.values() if len(group) > 1)
    return count, {"snapshot_sha256": digest.hexdigest(), "query_sha256": query_digest.hexdigest(),
                   "external_sha256": SHA256, "shared_sessions": shared}, costs


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def run(suite, engines, out, *, tools=None, repeats=5, source=None, style="natural"):
    external = suite == "longmemeval"
    if style not in ("natural", "keywords") or (external and style != "natural"):
        raise ValueError("the keyword diagnostic requires a Markdown suite")
    if not engines or len(set(engines)) != len(engines) or not set(engines).issubset(ENGINES):
        raise ValueError("choose distinct supported engines")
    if external != (source is not None) or not 1 <= repeats <= 10 or (external and repeats != 1):
        raise ValueError("use the pinned source and one pass only for LongMemEval-S")
    if not external and suite not in SUITES:
        raise ValueError("unknown suite")
    if out.resolve().is_relative_to(ROOT):
        raise ValueError("output must be outside the checkout")
    if set(engines) == {"second"}:
        tools = None
    elif not tools:
        raise ValueError("missing peer installation")
    info = local_info(tools)
    out.mkdir(mode=0o700)
    rows = []
    raw = out / "rows.jsonl"
    settings = settings_for(style)
    with tempfile.TemporaryDirectory() as scratch, raw.open("xb") as fp:
        def emit(row):
            rows.append(row)
            fp.write((json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n").encode())
            fp.flush()

        if external:
            count, digests, costs = record_histories(source, engines, tools, scratch, emit)
        else:
            count, digests, costs = record_md(suite, engines, tools, scratch, repeats, emit, settings)
    meta = {
        "protocol": PROTOCOL, "suite": suite, "engines": list(engines), "questions": count,
        "settings": settings,
        "repetitions": repeats, **digests,
        "case_digest": case_digest([r for r in rows if r["rep"] == 0 and r["engine"] == engines[0]]),
        "rows_sha256": sha256(raw.read_bytes()).hexdigest(), "costs": costs, "environment": info,
    }
    if local_info(tools) != info:
        raise ValueError("checkout or environment changed during the run")
    metrics = summary(meta, rows)
    write_json(out / "summary.json", metrics)
    (out / "report.md").write_text(render(meta, rows, metrics), encoding="utf-8")
    write_json(out / "manifest.json", meta)
    return not any(r["error"] for r in rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=[*SUITES, "longmemeval"], default="smoke")
    parser.add_argument("--style", choices=["natural", "keywords"], default="natural")
    parser.add_argument("--source", type=Path, help="verified LongMemEval-S file, external suite only")
    parser.add_argument("--engines", choices=ENGINES, nargs="+", default=["second"])
    parser.add_argument("--tools", type=Path, help="isolated peer installation")
    parser.add_argument("--out", type=Path, required=True, help="new private directory outside the checkout")
    parser.add_argument("--repeats", type=int, help="1–10, default 5 for Markdown and 1 for external")
    args = parser.parse_args()
    if args.out.resolve().is_relative_to(ROOT):
        parser.error("Use an output directory outside the checkout.")
    repeats = args.repeats if args.repeats is not None else (1 if args.suite == "longmemeval" else 5)
    try:
        ok = run(args.suite, args.engines, args.out, tools=args.tools, repeats=repeats,
                 source=args.source, style=args.style)
    except FileExistsError:
        parser.error("use a new output directory")
    except (OSError, ValueError, AdapterError) as exc:
        reason = str(exc) if isinstance(exc, AdapterError) else type(exc).__name__
        parser.error(f"incomplete run ({reason}). Check the selected inputs, engine installations and index.")
    if not ok:
        parser.exit(1, "Report includes unsuccessful searches. Inspect the error counts.\n")
    print("Benchmark complete. See report.md and the manifest in the selected output directory.")


if __name__ == "__main__":
    main()
