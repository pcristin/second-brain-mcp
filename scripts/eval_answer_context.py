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


def load_cases(path: Path) -> list[dict[str, Any]]:
    cases = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped:
            cases.append(json.loads(stripped))
    return cases


def _contains_term(text: str, term: str) -> bool:
    return str(term).lower() in text.lower()


def _expected_status(case: dict[str, Any]) -> str:
    return str(case.get("expected_status", "answered"))


def _status_matches(result: dict[str, Any], expected: str) -> bool:
    status = str(result.get("status", ""))
    missing_context = bool(result.get("missing_context"))
    if expected == "missing_context":
        return status == "missing_context" and missing_context
    if expected == "answered":
        return status == "answered" and not missing_context
    return status == expected


def _citation_paths(result: dict[str, Any]) -> list[str]:
    return [
        str(citation.get("path", ""))
        for citation in result.get("citations", [])
        if citation.get("path")
    ]


def _citation_matches(result: dict[str, Any], expected_paths: list[str]) -> bool:
    actual = set(_citation_paths(result))
    if not expected_paths:
        return not actual
    return all(path in actual for path in expected_paths)


def _expected_top_citation_path(case: dict[str, Any], expected_paths: list[str]) -> str:
    return str(case.get("expected_top_citation_path") or (expected_paths[0] if expected_paths else ""))


def _top_citation_matches(result: dict[str, Any], expected_path: str) -> bool:
    actual_paths = _citation_paths(result)
    if not expected_path:
        return not actual_paths
    return bool(actual_paths) and actual_paths[0] == expected_path


def _evaluate_case(vault: Vault, case: dict[str, Any], limit: int) -> dict[str, Any]:
    expected_status = _expected_status(case)
    result = vault.answer_context(case["query"], limit=int(case.get("limit", limit)))
    answer = str(result.get("answer", ""))
    expected_paths = [str(path) for path in case.get("expected_citation_paths", [])]
    expected_top_path = _expected_top_citation_path(case, expected_paths)
    required_terms = [str(term) for term in case.get("required_answer_terms", [])]
    forbidden_terms = [str(term) for term in case.get("forbidden_answer_terms", [])]

    status_ok = _status_matches(result, expected_status)
    citation_ok = _citation_matches(result, expected_paths)
    top_citation_ok = _top_citation_matches(result, expected_top_path)
    missing_required = [term for term in required_terms if not _contains_term(answer, term)]
    present_forbidden = [term for term in forbidden_terms if _contains_term(answer, term)]
    required_ok = not missing_required
    forbidden_ok = not present_forbidden
    return {
        "id": case["id"],
        "category": case.get("category", "uncategorized"),
        "gate": bool(case.get("gate")),
        "query": case["query"],
        "expected_status": expected_status,
        "actual_status": result.get("status"),
        "missing_context": bool(result.get("missing_context")),
        "expected_citation_paths": expected_paths,
        "expected_top_citation_path": expected_top_path,
        "citation_paths": _citation_paths(result),
        "status_correct": status_ok,
        "citation_hit": citation_ok,
        "top_citation_hit": top_citation_ok,
        "required_terms_present": required_ok,
        "forbidden_terms_absent": forbidden_ok,
        "missing_required_terms": missing_required,
        "present_forbidden_terms": present_forbidden,
        "passed": status_ok and citation_ok and top_citation_ok and required_ok and forbidden_ok,
    }


def _rate(hits: int, total: int) -> float:
    if total == 0:
        return 1.0
    return hits / total


def _summarize_reports(reports: list[dict[str, Any]], limit: int, mode: str) -> dict[str, Any]:
    status_hits = 0
    answered_status_hits = 0
    answered_status_total = 0
    missing_status_hits = 0
    missing_status_total = 0
    citation_hits = 0
    top_citation_hits = 0
    required_hits = 0
    forbidden_hits = 0

    for report in reports:
        if report["expected_status"] == "answered":
            answered_status_total += 1
            answered_status_hits += int(report["status_correct"])
        if report["expected_status"] == "missing_context":
            missing_status_total += 1
            missing_status_hits += int(report["status_correct"])
        status_hits += int(report["status_correct"])
        citation_hits += int(report["citation_hit"])
        top_citation_hits += int(report["top_citation_hit"])
        required_hits += int(report["required_terms_present"])
        forbidden_hits += int(report["forbidden_terms_absent"])

    denominator = max(1, len(reports))
    return {
        "mode": mode,
        "case_count": len(reports),
        "limit": limit,
        "answered_status_accuracy": _rate(answered_status_hits, answered_status_total),
        "missing_status_accuracy": _rate(missing_status_hits, missing_status_total),
        "status_accuracy": status_hits / denominator,
        "citation_hit_rate": citation_hits / denominator,
        "top_citation_hit_rate": top_citation_hits / denominator,
        "required_terms_rate": required_hits / denominator,
        "forbidden_terms_pass_rate": forbidden_hits / denominator,
        "passed": all(report["passed"] for report in reports),
        "cases": reports,
    }


def evaluate_dataset(vault: Vault, cases: list[dict[str, Any]], limit: int, mode: str) -> dict[str, Any]:
    reports = [_evaluate_case(vault, case, limit) for case in cases]
    return _summarize_reports(reports, limit, mode)


def _copy_fixture_pages(eval_root: Path, fixtures_dir: Path | None) -> None:
    if fixtures_dir is None or not fixtures_dir.exists():
        return
    for source in fixtures_dir.rglob("*"):
        if not source.is_file():
            continue
        destination = eval_root / source.relative_to(fixtures_dir)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def _fixture_vault(root: Path, fixtures_dir: Path | None) -> tuple[tempfile.TemporaryDirectory, Vault]:
    temp_dir = tempfile.TemporaryDirectory()
    eval_root = Path(temp_dir.name) / "vault"
    shutil.copytree(root / "wiki", eval_root / "wiki")
    _copy_fixture_pages(eval_root, fixtures_dir)
    vault = Vault(eval_root, openai_enabled=False)
    vault.rebuild_retrieval_index()
    return temp_dir, vault


def _fresh_dataset(
    root: Path,
    cases: list[dict[str, Any]],
    limit: int,
    fixtures_dir: Path | None,
) -> dict[str, Any]:
    temp_dir, vault = _fixture_vault(root, fixtures_dir)
    try:
        return evaluate_dataset(vault, cases, limit, "fresh")
    finally:
        temp_dir.cleanup()


def _live_dataset(
    root: Path,
    cases: list[dict[str, Any]],
    limit: int,
) -> dict[str, Any]:
    live_vault = Vault(root, openai_enabled=False)
    reports = [
        _evaluate_case(live_vault, case, limit)
        for case in cases
        if not case.get("uses_fixture")
    ]
    return _summarize_reports(reports, limit, "live")


def _fixture_dataset(
    root: Path,
    cases: list[dict[str, Any]],
    limit: int,
    fixtures_dir: Path | None,
) -> dict[str, Any] | None:
    fixture_cases = [case for case in cases if case.get("uses_fixture")]
    if not fixture_cases:
        return None
    temp_dir, fixture_vault = _fixture_vault(root, fixtures_dir)
    try:
        return evaluate_dataset(fixture_vault, fixture_cases, limit, "fixture")
    finally:
        temp_dir.cleanup()


def _default_fixtures_dir(root: Path) -> Path:
    return EVAL_ROOT / "answer_wiki"


def evaluate(
    root: Path,
    cases_path: Path,
    limit: int,
    fixtures_dir: Path | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    cases = load_cases(cases_path)
    resolved_fixtures = fixtures_dir if fixtures_dir is not None else _default_fixtures_dir(root)
    if resolved_fixtures is not None and not resolved_fixtures.is_absolute():
        resolved_fixtures = root / resolved_fixtures
    datasets: list[dict[str, Any]] = [
        _fresh_dataset(root, cases, limit, resolved_fixtures),
        _live_dataset(root, cases, limit),
    ]
    fixture_dataset = _fixture_dataset(root, cases, limit, resolved_fixtures)
    if fixture_dataset is not None:
        datasets.append(fixture_dataset)
    report = {
        "case_count": len(cases),
        "limit": limit,
        "answered_status_accuracy": min(dataset["answered_status_accuracy"] for dataset in datasets),
        "missing_status_accuracy": min(dataset["missing_status_accuracy"] for dataset in datasets),
        "status_accuracy": min(dataset["status_accuracy"] for dataset in datasets),
        "citation_hit_rate": min(dataset["citation_hit_rate"] for dataset in datasets),
        "top_citation_hit_rate": min(dataset["top_citation_hit_rate"] for dataset in datasets),
        "required_terms_rate": min(dataset["required_terms_rate"] for dataset in datasets),
        "forbidden_terms_pass_rate": min(dataset["forbidden_terms_pass_rate"] for dataset in datasets),
        "passed": all(dataset["passed"] for dataset in datasets),
        "cases": datasets[0]["cases"],
        "datasets": datasets,
    }
    record_metric(
        root,
        "eval_run",
        name="answer_context",
        ok=bool(report["passed"]),
        case_count=len(cases),
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return report

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=None,
                        help="Explicit vault to evaluate; default uses an isolated synthetic corpus")
    parser.add_argument("--cases", type=Path, default=Path("tests/evals/answer_cases.jsonl"))
    parser.add_argument("--fixtures-dir", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args()
    with evaluation_root(args.root) as root:
        cases_path = evaluation_path(root, args.cases)
        report = evaluate(root, cases_path, args.limit, args.fixtures_dir)
    report["corpus"] = "synthetic" if args.root is None else "explicit_vault"
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
