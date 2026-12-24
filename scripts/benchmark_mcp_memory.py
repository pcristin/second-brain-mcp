"""Linux RSS benchmark with a disposable wiki and optional, preinstalled models."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from second_brain_mcp import local_discovery, local_reader, local_reranker, local_translation
from second_brain_mcp.native_server import NativeServerSettings, create_app
from second_brain_mcp.vault import Vault


MODELS = (local_reranker, local_reader, local_discovery, local_translation)
QUESTION = "What color are the garden signs?"
PASSAGE = "The gardeners chose blue signs for the garden. A lantern marks the meeting place. "


def memory():
    metrics = {}
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(("VmRSS:", "VmHWM:")):
            key, value, _unit = line.split()
            metrics[key[:-1]] = round(int(value) / 1024, 1)
    return metrics


def prepare(root, count):
    notes = root / "wiki" / "decisions"
    notes.mkdir(parents=True)
    for i in range(count):
        body = PASSAGE if not i else f"Plant row {i} near the east wall."
        (notes / f"{i:06}.md").write_text(
            f"---\ntitle: Plot {i}\ntype: decision\nprivacy: personal\nstatus: active\nscope: garden\n"
            f"---\n# Plot {i}\n\n{body}\n", encoding="utf-8")
    vault = Vault(root, openai_enabled=False)
    settings = NativeServerSettings.from_env({
        "SECOND_BRAIN_ROOT": str(root),
        "SECOND_BRAIN_MCP_HTTP_TOKEN": secrets.token_hex(32),
    })
    app = create_app(settings, vault)
    vault.rebuild_retrieval_index()
    return app, vault


def infer(models):
    rank, reader, search, translate = models
    outputs = [
        rank(QUESTION, [{"title": "Plant signs", "snippet": PASSAGE * 4},
                        {"title": "Bridge", "snippet": "The bridge is by the river."}]),
        local_reader._read(reader, QUESTION, PASSAGE * 6),
        local_discovery.encode(search, "query: " + QUESTION).tolist(),
        local_translation._translate(translate, "ночной сад", time.monotonic() + 15),
    ]
    if not all(outputs):
        raise RuntimeError("Incomplete local inference")
    return hashlib.sha256(json.dumps(outputs, allow_nan=False).encode()).hexdigest()


def benchmark(root, pages, with_models, rounds):
    app, vault = prepare(root, pages)
    selection = vault.recall_context("blue signs", scope="garden", include_recent=False, include_semantic=False)
    if not app.routes or selection["recommended_context"][0]["path"] != "wiki/decisions/000000.md":
        raise RuntimeError("Synthetic recall failed")
    stats = {"pages": pages, "app_mib": memory()["VmRSS"]}
    if with_models:
        start = time.monotonic()
        models = [module.load(module.directory()) for module in MODELS]
        if not all(models):
            raise RuntimeError("Install all four pinned local model bundles and the local-rerank extra")
        stats.update(load_ms=round((time.monotonic() - start) * 1000), loaded_mib=memory()["VmRSS"])
        digest = infer(models)
        times = []
        for _ in range(rounds):
            start = time.monotonic()
            if infer(models) != digest:
                raise RuntimeError("Inconsistent inference output")
            times.append((time.monotonic() - start) * 1000)
        stats.update(output_sha256=digest, median_inference_ms=round(statistics.median(times), 2))
    final = memory()
    return dict(stats, warm_mib=final["VmRSS"], peak_mib=final["VmHWM"])


def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo"}:
        raise RuntimeError("Network access disabled during benchmark")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", type=int, default=2000)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--models", action="store_true", help="Run all five local ONNX graphs")
    args = parser.parse_args()
    if args.pages < 1 or args.rounds < 1:
        parser.error("Page and round counts must be positive")
    sys.addaudithook(offline)
    for key in list(os.environ):
        if key.startswith(("GIT_", "SECOND_BRAIN_")) and key not in {m.SETTING for m in MODELS}:
            del os.environ[key]
    with tempfile.TemporaryDirectory() as directory:
        print(json.dumps(benchmark(Path(directory), args.pages, args.models, args.rounds)))
