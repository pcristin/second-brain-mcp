#!/usr/bin/env python3
"""Validate the versioned SLO policy and deterministic release budgets."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Callable


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.eval_latency import evaluate as evaluate_latency
from scripts.eval_corpus import evaluation_root
from scripts.eval_recall import load_cases
from second_brain_mcp.metrics import ROLLING_WINDOW_SIZE
from second_brain_mcp.slo_policy import load_policy, runtime_contracts


LatencyEvaluator = Callable[..., dict[str, Any]]


def _validate_benchmark_corpus(root: Path, cases_path: Path) -> int:
    cases = [case for case in load_cases(cases_path)
             if case.get('gate') and not case.get('uses_fixture')]
    if not cases:
        raise ValueError('benchmark requires gating cases with expected evidence')
    wiki = root / 'wiki'
    for case in cases:
        expected = case.get('expected_paths')
        if not isinstance(expected, list) or not expected:
            raise ValueError('benchmark case requires expected evidence paths')
        for name in expected:
            path = root / name
            if (not path.resolve().is_relative_to(wiki.resolve()) or not path.is_file()
                    or not path.read_text(encoding='utf-8').strip()):
                raise ValueError('benchmark expected evidence is missing or empty')
    return sum(bool(path.read_text(encoding='utf-8').strip())
               for path in wiki.rglob('*.md') if path.is_file())


def evaluate(
    root: Path,
    *,
    policy_path: Path | None = None,
    latency_evaluator: LatencyEvaluator = evaluate_latency,
) -> dict[str, Any]:
    resolved_policy_path = policy_path or root / "config" / "slo-policy-v1.json"
    policy = load_policy(resolved_policy_path)
    profile = policy["release_profiles"]["ci"]
    cases_path = root / "tests" / "evals" / "recall_cases.jsonl"
    common = {
        "deadline_seconds": float(profile["deadline_seconds"]),
        "cases_path": cases_path,
    }
    with evaluation_root(None) as corpus_root:
        document_count = _validate_benchmark_corpus(corpus_root, cases_path)
        fast = latency_evaluator(
            corpus_root,
            mode="fast",
            iterations=int(profile["fast_iterations"]),
            **common,
        )
        balanced = latency_evaluator(
            corpus_root,
            mode="balanced",
            iterations=int(profile["balanced_iterations"]),
            **common,
        )
    checks = {
        "runtime.contracts": _equal_check(
            runtime_contracts(),
            policy["runtime_contracts"],
        ),
        "metrics.rolling_window_size": _equal_check(
            ROLLING_WINDOW_SIZE,
            policy["rolling_window_size"],
        ),
        "ci.fast.passed": _equal_check(fast.get("passed") is True, True),
        "ci.balanced.passed": _equal_check(balanced.get("passed") is True, True),
        "ci.fast.p95_ms": _max_check(
            fast.get("p95_ms"),
            profile["fast_p95_ms_max"],
        ),
        "ci.fast.p99_ms": _max_check(
            fast.get("p99_ms"),
            profile["fast_p99_ms_max"],
        ),
        "ci.balanced.max_ms": _max_check(
            balanced.get("max_ms"),
            profile["balanced_max_ms"],
        ),
    }
    return {
        "policy_version": policy["policy_version"],
        "metrics_schema_version": policy["metrics_schema_version"],
        "profile": "ci",
        "corpus": "synthetic",
        "corpus_document_count": document_count,
        "checks": checks,
        "benchmarks": {
            "fast": fast,
            "balanced": balanced,
        },
        "passed": all(
            check["state"] == "passing"
            for check in checks.values()
        ),
    }


def _max_check(observed: Any, budget: Any) -> dict[str, Any]:
    safe_budget = float(budget)
    try:
        if observed is None or isinstance(observed, bool):
            raise ValueError
        safe_observed = float(observed)
        valid = math.isfinite(safe_observed) and safe_observed >= 0
    except (TypeError, ValueError):
        safe_observed = None
        valid = False
    return {
        "state": (
            "passing"
            if valid and safe_observed is not None
            and safe_observed <= safe_budget
            else "failing"
        ),
        "observed": safe_observed,
        "operator": "<=",
        "budget": safe_budget,
    }


def _equal_check(observed: Any, budget: Any) -> dict[str, Any]:
    return {
        "state": "passing" if observed == budget else "failing",
        "observed": observed,
        "operator": "==",
        "budget": budget,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
    )
    parser.add_argument("--policy", type=Path)
    args = parser.parse_args(argv)
    report = evaluate(args.root, policy_path=args.policy)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
