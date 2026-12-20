#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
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


def load_cases(path: Path) -> list[dict[str, Any]]:
    cases = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped:
            cases.append(json.loads(stripped))
    return cases


def reciprocal_rank(results: list[dict[str, Any]], expected_paths: set[str]) -> float:
    for index, result in enumerate(results, start=1):
        if result["path"] in expected_paths:
            return 1.0 / index
    return 0.0


def expected_terms_match(root: Path, rel_path: str, expected_terms: list[str]) -> bool:
    if not expected_terms:
        return True
    text = (root / rel_path).read_text(encoding="utf-8", errors="replace").lower()
    text_terms = set(re.findall(r"[a-z0-9_]+", text))
    for term in expected_terms:
        lowered = str(term).lower()
        if lowered in text:
            continue
        tokens = re.findall(r"[a-z0-9_]+", lowered)
        if not tokens or not all(token in text_terms for token in tokens):
            return False
    return True


def evaluate_dataset(root: Path, vault: Vault, cases: list[dict[str, Any]], limit: int, mode: str) -> dict[str, Any]:
    reports = []
    recall_1 = 0
    recall_k = 0
    term_1 = 0
    rr_total = 0.0
    for case in cases:
        result = vault.recall_context(
            case["query"],
            limit=limit,
            include_recent=bool(case.get("include_recent", True)),
            page_types=case.get("page_types"),
            mode="fast",
        )
        results = result["recommended_context"]
        expected = set(case["expected_paths"])
        top_paths = [item["path"] for item in results]
        hit_at_1 = bool(top_paths[:1] and top_paths[0] in expected)
        hit_at_k = any(path in expected for path in top_paths[:limit])
        terms_at_1 = bool(
            hit_at_1
            and expected_terms_match(root, top_paths[0], list(case.get("expected_terms", [])))
        )
        rr = reciprocal_rank(results[:limit], expected)
        recall_1 += int(hit_at_1)
        recall_k += int(hit_at_k)
        term_1 += int(terms_at_1)
        rr_total += rr
        reports.append(
            {
                "id": case["id"],
                "category": case.get("category", "uncategorized"),
                "gate": bool(case.get("gate")),
                "query": case["query"],
                "expected_paths": sorted(expected),
                "expected_terms": list(case.get("expected_terms", [])),
                "top_paths": top_paths[:limit],
                "hit_at_1": hit_at_1,
                "hit_at_k": hit_at_k,
                "expected_terms_at_1": terms_at_1,
                "reciprocal_rank": rr,
            }
        )
    denominator = max(1, len(cases))
    return {
        "mode": mode,
        "case_count": len(cases),
        "limit": limit,
        "recall_at_1": recall_1 / denominator,
        "recall_at_3": recall_k / denominator,
        "expected_terms_at_1": term_1 / denominator,
        "mrr": rr_total / denominator,
        "cases": reports,
    }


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
    live = evaluate_dataset(root, Vault(root, openai_enabled=False), live_cases, limit, "live")
    datasets = [fresh, live]
    fixture_cases = [case for case in cases if case.get("uses_fixture")]
    if fixture_cases:
        temp_dir, fixture_vault, fixture_root = _fixture_vault(root, resolved_fixtures)
        try:
            datasets.append(evaluate_dataset(fixture_root, fixture_vault, fixture_cases, limit, "fixture"))
        finally:
            temp_dir.cleanup()
    report = {
        "case_count": len(cases),
        "limit": limit,
        "recall_at_1": min(dataset["recall_at_1"] for dataset in datasets),
        "recall_at_3": min(dataset["recall_at_3"] for dataset in datasets),
        "expected_terms_at_1": min(dataset["expected_terms_at_1"] for dataset in datasets),
        "mrr": min(dataset["mrr"] for dataset in datasets),
        "cases": fresh["cases"],
        "datasets": datasets,
    }
    report["passed"] = (
        report["recall_at_1"] == 1.0
        and report["recall_at_3"] == 1.0
        and report["expected_terms_at_1"] == 1.0
        and report["mrr"] == 1.0
    )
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
    parser.add_argument("--limit", type=int, default=3)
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
