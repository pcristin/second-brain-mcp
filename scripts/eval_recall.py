#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.server import Vault
from second_brain_mcp.metrics import record_metric
from scripts.eval_corpus import EVAL_ROOT, evaluation_path, evaluation_root
from scripts.retrieval_metrics import release_dataset, release_report, score_case


def load_cases(path: Path) -> list[dict[str, Any]]:
    cases = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped:
            cases.append(json.loads(stripped))
    return cases


def evaluate_dataset(root: Path, vault: Vault, cases: list[dict[str, Any]], limit: int, mode: str) -> dict[str, Any]:
    reports = []
    for case in cases:
        result = vault.recall_context(
            case["query"],
            limit=limit,
            include_recent=bool(case.get("include_recent", True)),
            page_types=case.get("page_types"),
            mode="fast",
        )
        reports.append(score_case(root, case, result["recommended_context"], limit,
                                  degraded=result.get("degraded", False)))
    return release_dataset(reports, limit, mode)


def _copy_fixture_pages(eval_root: Path, fixtures_dir: Path | None) -> None:
    if fixtures_dir is None or not fixtures_dir.exists():
        return
    for source in fixtures_dir.rglob("*"):
        if not source.is_file():
            continue
        destination = eval_root / source.relative_to(fixtures_dir)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def _fixture_vault(root: Path, fixtures_dir: Path | None) -> tuple[tempfile.TemporaryDirectory, Vault, Path]:
    temp_dir = tempfile.TemporaryDirectory()
    eval_root = Path(temp_dir.name) / "vault"
    shutil.copytree(root / "wiki", eval_root / "wiki")
    _copy_fixture_pages(eval_root, fixtures_dir)
    vault = Vault(eval_root, openai_enabled=False)
    vault.rebuild_retrieval_index()
    return temp_dir, vault, eval_root


def _default_fixtures_dir(root: Path) -> Path:
    return EVAL_ROOT / "recall_wiki"


def evaluate(root: Path, cases_path: Path, limit: int, fixtures_dir: Path | None = None) -> dict[str, Any]:
    started = time.monotonic()
    cases = load_cases(cases_path)
    resolved_fixtures = fixtures_dir if fixtures_dir is not None else _default_fixtures_dir(root)
    if resolved_fixtures is not None and not resolved_fixtures.is_absolute():
        resolved_fixtures = root / resolved_fixtures
    temp_dir, fresh_vault, eval_root = _fixture_vault(root, resolved_fixtures)
    try:
        fresh = evaluate_dataset(eval_root, fresh_vault, cases, limit, "fresh")
    finally:
        temp_dir.cleanup()
    live_cases = [case for case in cases if not case.get("uses_fixture")]
    datasets = [fresh]
    if live_cases:
        datasets.append(evaluate_dataset(root, Vault(root, openai_enabled=False), live_cases, limit, "live"))
    fixture_cases = [case for case in cases if case.get("uses_fixture")]
    if fixture_cases:
        temp_dir, fixture_vault, fixture_root = _fixture_vault(root, resolved_fixtures)
        try:
            datasets.append(evaluate_dataset(fixture_root, fixture_vault, fixture_cases, limit, "fixture"))
        finally:
            temp_dir.cleanup()
    report = release_report(datasets)
    record_metric(
        root,
        "eval_run",
        name="recall",
        ok=bool(report["passed"]),
        case_count=len(cases),
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=None,
                        help="Explicit vault to evaluate; default uses an isolated synthetic corpus")
    parser.add_argument("--cases", type=Path, default=Path("tests/evals/recall_cases.jsonl"))
    parser.add_argument("--fixtures-dir", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args()
    with evaluation_root(args.root) as root:
        cases_path = evaluation_path(root, args.cases)
        report = evaluate(root, cases_path, args.limit, args.fixtures_dir)
    report["corpus"] = "synthetic" if args.root is None else "explicit_vault"
    from scripts.eval_daily_recall import evaluate as evaluate_daily
    report["daily_recall"] = evaluate_daily()
    report["passed"] = report["passed"] and report["daily_recall"]["passed"]
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
