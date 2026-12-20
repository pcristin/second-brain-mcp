#!/usr/bin/env python3
"""Profile recall against a private, filtered vault snapshot.

The profiler never writes to the supplied snapshot. Each scenario gets a
second disposable copy so cold-index and changed-page runs cannot affect the
baseline snapshot or production data.
"""

from __future__ import annotations

import argparse
import cProfile
import io
import json
import os
from pathlib import Path
import pstats
import sqlite3
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable
import uuid


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.recall_profile_snapshot import (
    PROFILE_CACHE,
    PROFILE_DATABASES,
    PROFILE_FIXTURE,
    safe_snapshot_copy,
    validate_snapshot_root,
)
from second_brain_mcp.release_identity import current_release_id
from second_brain_mcp.recall_diagnostics import capture_recall_diagnostics
from second_brain_mcp.server import Vault
from scripts.recall_profile_metrics import _acceptance, _distribution, _nearest_rank
from scripts.recall_profile_diagnostics import sample_diagnostics


FAST_QUERY = "deployment provider configuration"
BALANCED_QUERY_SEEDS = (
    "deployment settings",
    "provider configuration",
    "vector embedding cache",
    "project release identity",
    "privacy preserving capture",
)
STAGE_NAMES = ("local", "embedding", "semantic", "ranking", "rerank", "total")


def make_profile_vault(root: Path, *, provider: str, mode: str) -> Vault:
    if provider not in {"fixture", "real"}:
        raise ValueError("provider must be fixture or real")
    if mode not in {"fast", "balanced"}:
        raise ValueError("mode must be fast or balanced")
    return Vault(root, openai_enabled=(provider == "real"))


def _readonly_counts(root: Path) -> dict[str, int]:
    pages = [path for path in (root / "wiki").rglob("*.md") if path.is_file()]
    result = {
        "pages": len(pages),
        "source_bytes": sum(path.stat().st_size for path in pages),
        "retrieval_cache_bytes": 0,
        "documents": 0,
        "chunks": 0,
        "embedded_chunks": 0,
    }
    database = root / PROFILE_CACHE / "retrieval.sqlite3"
    if database.is_file():
        result["retrieval_cache_bytes"] = database.stat().st_size
        uri_path = database.as_posix().replace("?", "%3f")
        connection = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True)
        try:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            for table, key in (
                ("documents", "documents"),
                ("chunks", "chunks"),
                ("chunk_embeddings", "embedded_chunks"),
            ):
                if table in tables:
                    result[key] = int(
                        connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    )
        finally:
            connection.close()
    return result


def _cprofile_report(vault: Vault) -> dict[str, Any]:
    profiler = cProfile.Profile()
    profiler.enable()
    vault.recall_context(
        FAST_QUERY,
        limit=5,
        include_recent=True,
        mode="fast",
        deadline_seconds=8.0,
    )
    profiler.disable()
    stream = io.StringIO()
    stats = pstats.Stats(profiler, stream=stream).sort_stats("cumulative")
    top = []
    for (filename, line, name), (primitive, calls, self_seconds, total_seconds, _callers) in list(
        stats.stats.items()
    ):
        top.append(
            {
                "function": f"{Path(filename).name}:{line}:{name}",
                "calls": calls,
                "self_ms": round(self_seconds * 1000, 3),
                "cumulative_ms": round(total_seconds * 1000, 3),
            }
        )
    top.sort(key=lambda item: item["cumulative_ms"], reverse=True)
    return {"calls": stats.total_calls, "top_functions": top[:20]}


def _profile_setup_index(vault: Vault) -> float:
    started = time.perf_counter()
    if not vault._ensure_fresh_retrieval_index():
        vault.rebuild_retrieval_index()
    return (time.perf_counter() - started) * 1000


def _record_sample(
    vault: Vault,
    query: str,
    mode: str,
    stage_samples: dict[str, list[float]],
    degraded_samples: list[bool],
    degraded_reasons: dict[str, int],
    cache_statuses: dict[str, int],
    sample_errors: dict[str, int],
    sample_error_lock: threading.Lock | None = None,
    diagnostic_samples: list[dict[str, Any]] | None = None,
) -> None:
    started = time.perf_counter()
    with capture_recall_diagnostics() as trace:
        try:
            result = vault.recall_context(
                query,
                limit=5,
                include_recent=True,
                mode=mode,
                deadline_seconds=8.0,
            )
        except Exception as exc:
            elapsed = (time.perf_counter() - started) * 1000
            stage_samples["total"].append(elapsed)
            degraded_samples.append(True)
            error_name = type(exc).__name__
            if sample_error_lock is None:
                sample_errors[error_name] = sample_errors.get(error_name, 0) + 1
            else:
                with sample_error_lock:
                    sample_errors[error_name] = sample_errors.get(error_name, 0) + 1
            degraded_reasons["profile_exception"] = degraded_reasons.get("profile_exception", 0) + 1
            if diagnostic_samples is not None:
                diagnostic_samples.append(sample_diagnostics({}, trace.snapshot()))
            return

    elapsed = (time.perf_counter() - started) * 1000
    degraded_samples.append(bool(result.get("degraded")))
    timings = result.get("stage_timings_ms") or {}
    for stage in STAGE_NAMES:
        value = elapsed if stage == "total" else timings.get(stage)
        if isinstance(value, (int, float)):
            stage_samples[stage].append(float(value))
    cache_status = str(result.get("cache_status") or "unknown")
    cache_statuses[cache_status] = cache_statuses.get(cache_status, 0) + 1
    for reason in result.get("degraded_reasons", []):
        key = str(reason)
        degraded_reasons[key] = degraded_reasons.get(key, 0) + 1
    if diagnostic_samples is not None:
        diagnostic_samples.append(sample_diagnostics(result, trace.snapshot()))


def _profile_queries(mode: str, provider: str, iterations: int) -> list[str]:
    if mode != "balanced" or provider != "real":
        return [FAST_QUERY] * iterations
    nonce = uuid.uuid4().hex[:10]
    return [
        f"{BALANCED_QUERY_SEEDS[(index // 2) % len(BALANCED_QUERY_SEEDS)]} profile-{nonce}-{index // 2}"
        for index in range(iterations)
    ]


def _remove_derived_databases(root: Path) -> None:
    for name in PROFILE_DATABASES:
        path = root / PROFILE_CACHE / name
        for candidate in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
            candidate.unlink(missing_ok=True)


def _write_fixture_page(root: Path, generation: int) -> None:
    path = root / PROFILE_FIXTURE
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(
        "---\ntitle: Recall profile fixture\ntype: project\nstatus: active\n---\n"
        f"\nSynthetic profile generation {generation}.\n",
        encoding="utf-8",
    )
    os.chmod(path, 0o600)


def _run_concurrent(
    vault: Vault,
    prepare_refresh: Callable[[], None],
    iterations: int,
    mode: str,
    queries: list[str],
    stage_samples: dict[str, list[float]],
    degraded_samples: list[bool],
    degraded_reasons: dict[str, int],
    cache_statuses: dict[str, int],
    sample_errors: dict[str, int],
    scenario_errors: dict[str, int],
    diagnostic_samples: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    reader_count = 4
    # Release readers and the refresh together only after the page is stale.
    # Otherwise a scan of the old page can be shared with the refresh worker.
    start_barrier = threading.Barrier(reader_count + 1, action=prepare_refresh)
    sample_error_lock = threading.Lock()
    refresh_samples: list[float] = []
    refresh_error: str | None = None

    def read_batch(worker_number: int) -> None:
        start_barrier.wait(timeout=15)
        for index in range(worker_number, iterations, reader_count):
            _record_sample(
                vault,
                queries[index],
                mode,
                stage_samples,
                degraded_samples,
                degraded_reasons,
                cache_statuses,
                sample_errors,
                sample_error_lock,
                diagnostic_samples,
            )

    def controlled_refresh() -> None:
        nonlocal refresh_error
        start_barrier.wait(timeout=15)
        started = time.perf_counter()
        try:
            if not vault._ensure_fresh_retrieval_index():
                raise RuntimeError("controlled refresh failed")
        except Exception as exc:
            refresh_error = type(exc).__name__
        finally:
            refresh_samples.append((time.perf_counter() - started) * 1000)

    with ThreadPoolExecutor(max_workers=reader_count + 1) as executor:
        futures = [executor.submit(read_batch, worker) for worker in range(reader_count)]
        refresh_future = executor.submit(controlled_refresh)
        for future in as_completed([*futures, refresh_future]):
            try:
                future.result()
            except Exception as exc:
                error_name = type(exc).__name__
                scenario_errors[error_name] = scenario_errors.get(error_name, 0) + 1
    if refresh_error:
        scenario_errors[refresh_error] = scenario_errors.get(refresh_error, 0) + 1
    stage_samples["index_refresh"].extend(refresh_samples)
    return {
        "reader_count": reader_count,
        "controlled_refresh_count": 1,
        "controlled_refresh_kind": "stale_page",
    }


def profile_scenario(
    snapshot_root: Path,
    *,
    mode: str,
    provider: str,
    scenario: str,
    iterations: int,
) -> dict[str, Any]:
    if scenario not in {"warm", "cold", "changed", "concurrent"}:
        raise ValueError("scenario must be warm, cold, changed, or concurrent")
    if mode not in {"fast", "balanced"}:
        raise ValueError("mode must be fast or balanced")
    if provider not in {"fixture", "real"}:
        raise ValueError("provider must be fixture or real")
    if iterations < 1:
        raise ValueError("iterations must be positive")
    snapshot = validate_snapshot_root(snapshot_root)
    if provider == "real" and not os.environ.get("OPENAI_API_KEY"):
        raise ValueError("real provider profile requires existing enabled provider configuration")

    iterations = int(iterations)
    stage_samples: dict[str, list[float]] = {stage: [] for stage in STAGE_NAMES}
    stage_samples["index_refresh"] = []
    stage_samples["cold_index_population"] = []
    degraded_samples: list[bool] = []
    degraded_reasons: dict[str, int] = {}
    cache_statuses: dict[str, int] = {}
    sample_errors: dict[str, int] = {}
    scenario_errors: dict[str, int] = {}
    diagnostic_samples: list[dict[str, Any]] = []
    scenario_counts: dict[str, Any] = {}
    setup_ms = 0.0
    cprofile_report: dict[str, Any] = {"calls": 0, "top_functions": []}

    with tempfile.TemporaryDirectory(prefix="second-brain-recall-profile-") as temporary:
        temporary_root = Path(temporary)
        scenario_root = safe_snapshot_copy(snapshot, temporary_root / "scenario")
        cprofile_root = safe_snapshot_copy(snapshot, temporary_root / "cprofile")
        cprofile_vault = make_profile_vault(cprofile_root, provider=provider, mode="fast")
        if not cprofile_vault._ensure_fresh_retrieval_index():
            cprofile_vault.rebuild_retrieval_index()
        cprofile_report = _cprofile_report(cprofile_vault)

        if scenario in {"changed", "concurrent"}:
            _write_fixture_page(scenario_root, 0)
        if scenario == "cold":
            _remove_derived_databases(scenario_root)

        vault = make_profile_vault(scenario_root, provider=provider, mode=mode)
        if scenario == "cold":
            started = time.perf_counter()
            vault.rebuild_retrieval_index()
            stage_samples["cold_index_population"].append(
                (time.perf_counter() - started) * 1000
            )
        else:
            setup_ms = _profile_setup_index(vault)

        queries = _profile_queries(mode, provider, iterations)
        if scenario == "changed":
            for index in range(iterations):
                _write_fixture_page(scenario_root, index + 1)
                _record_sample(
                    vault,
                    queries[index],
                    mode,
                    stage_samples,
                    degraded_samples,
                    degraded_reasons,
                    cache_statuses,
                    sample_errors,
                    diagnostic_samples=diagnostic_samples,
                )
        elif scenario == "concurrent":
            scenario_counts.update(
                _run_concurrent(
                    vault,
                    lambda: _write_fixture_page(scenario_root, iterations + 1),
                    iterations,
                    mode,
                    queries,
                    stage_samples,
                    degraded_samples,
                    degraded_reasons,
                    cache_statuses,
                    sample_errors,
                    scenario_errors,
                    diagnostic_samples,
                )
            )
        else:
            for query in queries:
                _record_sample(
                    vault,
                    query,
                    mode,
                    stage_samples,
                    degraded_samples,
                    degraded_reasons,
                    cache_statuses,
                    sample_errors,
                    diagnostic_samples=diagnostic_samples,
                )

        corpus_size = _readonly_counts(scenario_root)
        cache_counts = dict(cache_statuses)
        profile_errors = dict(sample_errors)
        profile_scenario_errors = dict(scenario_errors)
        successful_sample_count = len(degraded_samples) - sum(degraded_samples)
        runtime_release_id = current_release_id(scenario_root)

    measured_stages = {
        stage: _distribution(values)
        for stage, values in stage_samples.items()
        if values
    }
    degradation_rate = (
        sum(degraded_samples) / len(degraded_samples)
        if degraded_samples
        else None
    )
    acceptance, thresholds = _acceptance(
        mode,
        provider,
        stage_samples,
        degraded_sample_count=sum(degraded_samples),
        sample_count=len(degraded_samples),
        requested_sample_count=iterations,
        successful_sample_count=successful_sample_count,
        sample_error_count=sum(profile_errors.values()),
        scenario_error_count=sum(profile_scenario_errors.values()),
    )
    return {
        "release_id": runtime_release_id,
        "corpus_size": corpus_size,
        "scenario": scenario,
        "mode": mode,
        "provider": provider,
        "sample_count": iterations,
        "successful_sample_count": successful_sample_count,
        "stage_distributions": measured_stages,
        "degradation_reasons": dict(sorted(degraded_reasons.items())),
        "degradation_rate": degradation_rate,
        "sample_errors": dict(sorted(profile_errors.items())),
        "scenario_errors": dict(sorted(profile_scenario_errors.items())),
        "cache_status_counts": dict(sorted(cache_counts.items())),
        "sample_diagnostics": diagnostic_samples,
        "setup_index_ms": round(setup_ms, 3),
        "scenario_counts": scenario_counts,
        "cprofile": cprofile_report,
        "thresholds": thresholds,
        "passed": acceptance,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="filtered private vault snapshot")
    parser.add_argument("--mode", choices=("fast", "balanced"), required=True)
    parser.add_argument("--provider", choices=("fixture", "real"), required=True)
    parser.add_argument(
        "--scenario",
        choices=("warm", "cold", "changed", "concurrent"),
        required=True,
    )
    parser.add_argument("--iterations", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        report = profile_scenario(
            args.root,
            mode=args.mode,
            provider=args.provider,
            scenario=args.scenario,
            iterations=args.iterations,
        )
    except ValueError as exc:
        parser.error(str(exc))
    output = json.dumps(report, indent=2, sort_keys=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(output + "\n", encoding="utf-8")
    print(output)
    return 0 if report["passed"] is not False else 1


if __name__ == "__main__":
    raise SystemExit(main())
