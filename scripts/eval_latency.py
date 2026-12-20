#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.metrics import nearest_rank_percentile, record_metric
from second_brain_mcp.server import Vault
from scripts.eval_recall import load_cases
from scripts.eval_semantic import FixtureOpenAIClient


class LatencyFixture(FixtureOpenAIClient):
    """Exercise the complete score and merge path without using answer labels."""

    def rerank_results(self, query, candidates, model, timeout_seconds=None):
        return [{"path": item["path"], "score": 1.0 - i / len(candidates)}
                for i, item in enumerate(candidates)]


def _fixture_vault(source, destination):
    # Never mix synthetic vectors or query cache entries into --root.
    wiki = source / "wiki"
    if not wiki.is_dir() or wiki.is_symlink():
        raise ValueError("balanced fixture requires a local wiki")
    for page in wiki.rglob("*.md"):
        if page.is_file() and not page.is_symlink():
            target = destination / page.relative_to(source)
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_bytes(page.read_bytes())
    vault = Vault(destination, openai_enabled=True, openai_client=LatencyFixture(),
                  embedding_model="fixture", embedding_dimensions=3)
    vault.reindex_embeddings()
    return vault


def evaluate(
    root: Path,
    *,
    mode: str,
    iterations: int,
    deadline_seconds: float,
    cases_path: Path,
    provider: str = "fixture",
) -> dict[str, Any]:
    if provider not in {"fixture", "real"}:
        raise ValueError("provider must be fixture or real")
    if provider == "real" and not os.environ.get("OPENAI_API_KEY"):
        raise ValueError("real provider evaluation requires existing enabled provider configuration")
    started = time.monotonic()
    cases = [
        case
        for case in load_cases(cases_path)
        if case.get("gate") and not case.get("uses_fixture")
    ]
    if not cases:
        raise ValueError("latency evaluation requires at least one live gating case")
    if provider == "fixture" and mode == "balanced":
        with tempfile.TemporaryDirectory(prefix="balanced-fixture-") as temp:
            vault = _fixture_vault(root, Path(temp))
            return _measure(vault, root, cases, mode, iterations, deadline_seconds, provider, started)
    vault = Vault(root, openai_enabled=(provider == "real"))
    vault.rebuild_retrieval_index()
    return _measure(vault, root, cases, mode, iterations, deadline_seconds, provider, started)


def _measure(vault, root, cases, mode, iterations, deadline_seconds, provider, started):
    durations: list[int] = []
    degraded = 0
    timeouts = 0
    completed_balanced = 0
    cache_counts: dict[str, int] = {}
    for index in range(max(1, int(iterations))):
        case = cases[index % len(cases)]
        result = vault.recall_context(
            case["query"],
            limit=3,
            include_recent=True,
            mode=mode,
            deadline_seconds=deadline_seconds,
        )
        duration = int(result["stage_timings_ms"]["total"])
        durations.append(duration)
        degraded += int(bool(result.get("degraded")))
        if (result.get("mode_used") == "balanced" and result.get("rerank_status") == "succeeded"
                and result.get("recommended_context") and not result.get("degraded")):
            completed_balanced += 1
        timeouts += int(
            any(
                "timeout" in str(reason)
                for reason in result.get("degraded_reasons", [])
            )
        )
        cache_status = str(result.get("cache_status") or "unknown")
        cache_counts[cache_status] = cache_counts.get(cache_status, 0) + 1

    p50 = nearest_rank_percentile(durations, 0.50)
    p95 = nearest_rank_percentile(durations, 0.95)
    p99 = nearest_rank_percentile(durations, 0.99)
    maximum = max(durations)
    count = len(durations)
    passed = (
        (mode != "fast" or (p95 <= 1000 and p99 <= 2000))
        and (provider != "fixture" or (not degraded and (mode != "balanced" or completed_balanced == count)))
        and (
            mode != "balanced"
            or (p95 <= 5000 and (degraded / count) <= 0.05)
        )
    )
    report: dict[str, Any] = {
        "mode": mode,
        "provider": provider,
        "iterations": count,
        "deadline_seconds": deadline_seconds,
        "p50_ms": p50,
        "p95_ms": p95,
        "p99_ms": p99,
        "max_ms": maximum,
        "degradation_rate": degraded / count,
        "completed_balanced": completed_balanced,
        "timeout_rate": timeouts / count,
        "cache_rates": {
            key: value / count
            for key, value in sorted(cache_counts.items())
        },
        "passed": passed,
    }
    record_metric(
        root,
        "eval_run",
        name=f"latency_{mode}",
        ok=passed,
        case_count=count,
        duration_ms=int((time.monotonic() - started) * 1000),
        p50_ms=p50,
        p95_ms=p95,
        p99_ms=p99,
        max_ms=maximum,
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--root",
        type=Path,
        required=True,
        help="Explicit memory vault to benchmark; application code is not a benchmark corpus",
    )
    parser.add_argument("--mode", choices=("fast", "balanced"), default="fast")
    parser.add_argument("--provider", choices=("fixture", "real"), default="fixture")
    parser.add_argument("--iterations", type=int, default=100)
    parser.add_argument("--deadline-seconds", type=float, default=8.0)
    parser.add_argument(
        "--cases",
        type=Path,
        default=Path("tests/evals/recall_cases.jsonl"),
    )
    args = parser.parse_args()
    cases_path = args.cases
    if not cases_path.is_absolute() and (args.root / cases_path).exists():
        cases_path = args.root / cases_path
    report = evaluate(
        args.root,
        mode=args.mode,
        iterations=args.iterations,
        deadline_seconds=args.deadline_seconds,
        cases_path=cases_path,
        provider=args.provider,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
