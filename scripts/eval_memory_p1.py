#!/usr/bin/env python3
"""Deterministic held-out evaluation for adaptive personal-memory behavior."""

from __future__ import annotations

import argparse
import json
import tempfile
import time
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.claim_extraction import extract_page_intelligence
from second_brain_mcp.claim_models import effective_claim_status
from second_brain_mcp.entity_resolution import entity_id_for
from second_brain_mcp.memory_graph import MemoryGraph
from second_brain_mcp.memory_lifecycle import MemoryLifecycle
from second_brain_mcp.reranker import run_reranker
from second_brain_mcp.trust_policy import (
    can_influence_default_recall,
    is_protected_memory,
    retention_for_memory,
    trust_zone_for_path,
)
from second_brain_mcp.vault import Vault


def load_cases(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _page(case: dict[str, Any], *, body: str | None = None) -> str:
    metadata = {
        "title": case.get("title", "Held Out Memory"),
        "type": case.get("page_type", "concept"),
        "status": case.get("status", "active"),
        "privacy": "personal",
        **case.get("metadata", {}),
    }
    frontmatter = "\n".join(f"{key}: {value}" for key, value in metadata.items())
    content = body if body is not None else case.get(
        "body",
        "The user prefers concise updates.",
    )
    return f"---\n{frontmatter}\n---\n# {metadata['title']}\n{content}\n"


def _assert_expected(actual: Any, expected: Any, field: str) -> None:
    if actual != expected:
        raise AssertionError(f"{field}: expected {expected!r}, got {actual!r}")


def _evaluate_claim(case: dict[str, Any]) -> None:
    info = extract_page_intelligence("wiki/concepts/held-out.md", _page(case))
    if not info.claims:
        raise AssertionError("no claims extracted")
    claim = info.claims[0]
    for field, expected in case["expected"].items():
        actual = getattr(claim, field)
        if field == "status":
            actual = effective_claim_status(
                actual,
                claim.valid_from,
                claim.valid_until,
                case.get("as_of", "2026-07-19"),
            )
        _assert_expected(actual, expected, field)


def _evaluate_entity(case: dict[str, Any]) -> None:
    left = entity_id_for(case["name"], case.get("entity_kind", "entity"))
    right = entity_id_for(case["alias"], case.get("entity_kind", "entity"))
    _assert_expected(left == right, case.get("same", True), "same_entity")


def _evaluate_trust(case: dict[str, Any]) -> None:
    metadata = {"type": case.get("page_type", "concept"), **case.get("metadata", {})}
    zone = trust_zone_for_path(case["path"], metadata)
    expected = case["expected"]
    _assert_expected(zone.value, expected["zone"], "zone")
    _assert_expected(
        can_influence_default_recall(zone),
        expected["default_recall"],
        "default_recall",
    )
    _assert_expected(
        is_protected_memory(case["path"], metadata),
        expected["protected"],
        "protected",
    )
    if "retention" in expected:
        _assert_expected(
            retention_for_memory(metadata),
            expected["retention"],
            "retention",
        )


def _evaluate_graph(case: dict[str, Any]) -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        page = root / case.get("path", "wiki/concepts/held-out.md")
        page.parent.mkdir(parents=True)
        page.write_text(_page(case), encoding="utf-8")
        graph = MemoryGraph(root, root / ".second-brain-cache/retrieval.sqlite3")
        graph.rebuild()
        results = graph.recall_results(case["query"], limit=5)
        if case.get("expect_match", True):
            if page.relative_to(root).as_posix() not in {
                item["path"] for item in results
            }:
                raise AssertionError("expected graph path was not recalled")
        elif results:
            raise AssertionError("graph should abstain")


def _evaluate_provenance(case: dict[str, Any]) -> None:
    info = extract_page_intelligence("wiki/concepts/provenance.md", _page(case))
    if not info.claims:
        raise AssertionError("no provenance-bearing claim")
    claim = info.claims[0]
    provenance = info.provenance[claim.claim_id]
    for field, expected in case["expected"].items():
        actual = getattr(provenance, field)
        if expected == "nonempty":
            if not actual:
                raise AssertionError(f"{field} should be nonempty")
        else:
            _assert_expected(actual, expected, field)


def _lifecycle_page(
    root: Path,
    path: str,
    *,
    page_type: str,
    trust_zone: str,
) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        _page(
            {
                "title": Path(path).stem,
                "page_type": page_type,
                "metadata": {
                    "trust_zone": trust_zone,
                    "retention": (
                        "permanent" if trust_zone == "protected" else "standard"
                    ),
                },
            }
        ),
        encoding="utf-8",
    )


def _evaluate_lifecycle(case: dict[str, Any]) -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        path = case.get("path", "wiki/concepts/memory.md")
        _lifecycle_page(
            root,
            path,
            page_type=case.get("page_type", "concept"),
            trust_zone=case.get("trust_zone", "canonical"),
        )
        lifecycle = MemoryLifecycle(
            root,
            root / ".second-brain-cache/retrieval.sqlite3",
        )
        action = case["action"]
        if action == "retract_restore":
            lifecycle.retract(path, reason="held-out correction")
            if "status: archived" not in (root / path).read_text():
                raise AssertionError("retraction did not archive")
            lifecycle.restore(path, reason="held-out verification")
            if "status: active" not in (root / path).read_text():
                raise AssertionError("restoration did not restore")
        elif action == "forget_preview":
            preview = lifecycle.forget(path, reason="held-out deletion")
            _assert_expected(
                preview["protected"],
                case["expected_protected"],
                "protected",
            )
        elif action == "forget_execute":
            preview = lifecycle.forget(path, reason="held-out deletion")
            lifecycle.forget(
                path,
                reason="held-out deletion",
                confirmation_digest=preview["confirmation_digest"],
            )
            if (root / path).exists() or lifecycle.status()["tombstones"] != 1:
                raise AssertionError("forgetting did not delete with tombstone")
        elif action == "consolidate":
            target = "wiki/concepts/consolidated.md"
            _lifecycle_page(
                root,
                target,
                page_type="concept",
                trust_zone="canonical",
            )
            other = "wiki/logs/other.md"
            _lifecycle_page(
                root,
                other,
                page_type="log",
                trust_zone="canonical",
            )
            result = lifecycle.mark_consolidated([path, other], target)
            _assert_expected(result["sources_marked"], 2, "sources_marked")


def _evaluate_source_isolation(case: dict[str, Any]) -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "wiki").mkdir()
        source = root / "raw/sources/evidence.md"
        source.parent.mkdir(parents=True)
        source.write_text(f"# Evidence\n{case['marker']}\n", encoding="utf-8")
        vault = Vault(root)
        if vault.search_wiki(case["marker"]):
            raise AssertionError("raw source influenced default search")
        if not vault.search_sources(case["marker"]):
            raise AssertionError("explicit source search missed evidence")


def _evaluate_reranker(case: dict[str, Any]) -> None:
    candidates = [
        {"path": "wiki/a.md"},
        {"path": "wiki/b.md"},
    ]
    calls = 0

    def rerank(_query, current, model, timeout_seconds=None):
        nonlocal calls
        calls += 1
        mode = case["mode"]
        if mode == "full":
            return [
                {"path": item["path"], "score": 0.9 - index * 0.2}
                for index, item in enumerate(current)
            ]
        if mode == "partial_recovered":
            return [{"path": current[0]["path"], "score": 0.8}]
        if mode == "partial":
            return [{"path": "wiki/a.md", "score": 0.8}]
        if mode == "invalid":
            return [{"path": "wiki/a.md", "score": "invalid"}]
        if mode == "fallback" and model == "primary":
            raise RuntimeError("unavailable")
        return [
            {"path": item["path"], "score": 0.7}
            for item in current
        ]

    models = ["primary", "fallback"] if case["mode"] == "fallback" else ["primary"]
    result = run_reranker(
        rerank,
        "held-out",
        candidates,
        models,
        deadline_seconds=1.0,
    )
    _assert_expected(result.status, case["expected_status"], "status")
    _assert_expected(result.failure_code, case["expected_failure"], "failure")
    _assert_expected(len(result.scores), case["expected_scores"], "score_count")


HANDLERS = {
    "claim": _evaluate_claim,
    "entity": _evaluate_entity,
    "trust": _evaluate_trust,
    "graph": _evaluate_graph,
    "provenance": _evaluate_provenance,
    "lifecycle": _evaluate_lifecycle,
    "source_isolation": _evaluate_source_isolation,
    "reranker": _evaluate_reranker,
}


def evaluate(path: Path) -> dict[str, Any]:
    started = time.monotonic()
    cases = load_cases(path)
    reports = []
    category_passes: Counter[str] = Counter()
    for case in cases:
        error = ""
        try:
            HANDLERS[case["kind"]](case)
            category_passes[case["category"]] += 1
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        reports.append(
            {
                "id": case["id"],
                "category": case["category"],
                "passed": not error,
                "error": error,
            }
        )
    passed = sum(item["passed"] for item in reports)
    return {
        "case_count": len(cases),
        "passed_cases": passed,
        "failed_cases": len(cases) - passed,
        "passed": passed == len(cases),
        "category_passes": dict(category_passes),
        "duration_ms": int((time.monotonic() - started) * 1000),
        "cases": reports,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--cases",
        type=Path,
        default=Path("tests/evals/p1_memory_cases.jsonl"),
    )
    args = parser.parse_args()
    report = evaluate(args.cases)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
