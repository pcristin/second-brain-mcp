"""Versioned, private-safe SLO policy loading and evaluation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mcp_types.version import LATEST_PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS


POLICY_REL = "config/slo-policy-v1.json"
METRICS_SCHEMA_VERSION = "1"
EMBEDDING_LINEAGE_CONTRACT_VERSION = "1"
EXPECTED_ROLLING_WINDOW_SIZE = 1000
CHECK_STATES = {"passing", "failing", "insufficient_data"}
REQUIRED_POLICY_FIELDS = {
    "policy_version",
    "metrics_schema_version",
    "rolling_window_size",
    "runtime_contracts",
    "required_release_gates",
    "live_slos",
    "release_profiles",
}


def load_policy(path: Path | None = None) -> dict[str, Any]:
    policy_path = path or Path(__file__).resolve().parents[1] / POLICY_REL
    try:
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid SLO policy: {type(exc).__name__}") from exc
    validate_policy(policy)
    return policy


def validate_policy(policy: dict[str, Any]) -> None:
    if not isinstance(policy, dict):
        raise ValueError("SLO policy must be an object")
    if set(policy) != REQUIRED_POLICY_FIELDS:
        raise ValueError("SLO policy fields do not match schema v1")
    if (
        not isinstance(policy.get("policy_version"), str)
        or not policy["policy_version"].strip()
    ):
        raise ValueError("SLO policy version is invalid")
    if policy.get("metrics_schema_version") != METRICS_SCHEMA_VERSION:
        raise ValueError("SLO metrics schema version mismatch")
    if policy.get("rolling_window_size") != EXPECTED_ROLLING_WINDOW_SIZE:
        raise ValueError("SLO rolling window mismatch")
    if policy.get("runtime_contracts") != runtime_contracts():
        raise ValueError("SLO runtime contract mismatch")
    gates = policy.get("required_release_gates")
    if not isinstance(gates, list) or not gates or len(gates) != len(set(gates)):
        raise ValueError("SLO release gates must be a unique non-empty list")
    live_slos = policy.get("live_slos")
    if not isinstance(live_slos, dict) or set(live_slos) != {
        "fast_recall",
        "balanced_recall",
        "capture",
    }:
        raise ValueError("SLO live budgets do not match schema v1")
    _validate_budget_fields(
        live_slos["fast_recall"],
        {"min_samples", "p95_ms_max", "p99_ms_max"},
    )
    _validate_budget_fields(
        live_slos["balanced_recall"],
        {
            "min_samples",
            "p95_ms_max",
            "degradation_rate_max",
            "hard_deadline_ms",
            "transport_overhead_ms_max",
        },
    )
    _validate_budget_fields(
        live_slos["capture"],
        {"min_samples", "accepted_rate_min", "accepted_outcomes"},
    )
    outcomes = live_slos["capture"]["accepted_outcomes"]
    if (
        not isinstance(outcomes, list)
        or not outcomes
        or any(not isinstance(value, str) or not value for value in outcomes)
    ):
        raise ValueError("SLO capture accepted-outcome budget is invalid")
    profiles = policy.get("release_profiles")
    if not isinstance(profiles, dict) or set(profiles) != {"ci", "production"}:
        raise ValueError("SLO release profiles do not match schema v1")
    _validate_budget_fields(
        profiles["ci"],
        {
            "fast_iterations",
            "balanced_iterations",
            "fast_p95_ms_max",
            "fast_p99_ms_max",
            "balanced_max_ms",
            "deadline_seconds",
        },
    )
    _validate_budget_fields(
        profiles["production"],
        {"fast_iterations", "balanced_iterations"},
    )


def runtime_contracts() -> dict[str, Any]:
    from .retrieval import RETRIEVAL_CHUNK_ID_VERSION
    from .vault_support import (
        RETRIEVAL_POLICY_VERSION,
        SERVER_VERSION,
    )

    return {
        "server_version": SERVER_VERSION,
        "protocol_version": LATEST_PROTOCOL_VERSION,
        "supported_protocol_versions": list(SUPPORTED_PROTOCOL_VERSIONS),
        "retrieval_policy_version": RETRIEVAL_POLICY_VERSION,
        "chunk_identity_version": RETRIEVAL_CHUNK_ID_VERSION,
        "embedding_lineage_contract_version": EMBEDDING_LINEAGE_CONTRACT_VERSION,
        "metrics_schema_version": METRICS_SCHEMA_VERSION,
    }


def evaluate_metrics(
    policy: dict[str, Any],
    metrics: dict[str, Any],
) -> dict[str, Any]:
    validate_policy(policy)
    budgets = policy["live_slos"]
    modes = metrics.get("latency", {}).get("recall_by_mode", {})
    fast = _mapping(modes.get("fast"))
    balanced = _mapping(modes.get("balanced"))
    fast_samples = _integer(fast.get("count"))
    balanced_samples = _integer(balanced.get("count"))
    capture = _mapping(metrics.get("capture_outcomes"))
    capture_samples = _integer(capture.get("total"))
    outcomes = _mapping(capture.get("by_outcome"))
    accepted = sum(
        _integer(outcomes.get(outcome))
        for outcome in budgets["capture"]["accepted_outcomes"]
    )
    degradation = _mapping(metrics.get("recall_degradations"))
    degraded_modes = _mapping(degradation.get("by_mode"))
    degraded_balanced = _integer(degraded_modes.get("balanced"))

    checks = {
        "recall.fast.p95_ms": _check(
            observed=_number(fast.get("p95_ms")),
            operator="<=",
            budget=_number(budgets["fast_recall"]["p95_ms_max"]),
            samples=fast_samples,
            required_samples=_integer(budgets["fast_recall"]["min_samples"]),
            unit="ms",
        ),
        "recall.fast.p99_ms": _check(
            observed=_number(fast.get("p99_ms")),
            operator="<=",
            budget=_number(budgets["fast_recall"]["p99_ms_max"]),
            samples=fast_samples,
            required_samples=_integer(budgets["fast_recall"]["min_samples"]),
            unit="ms",
        ),
        "recall.balanced.p95_ms": _check(
            observed=_number(balanced.get("p95_ms")),
            operator="<=",
            budget=_number(budgets["balanced_recall"]["p95_ms_max"]),
            samples=balanced_samples,
            required_samples=_integer(budgets["balanced_recall"]["min_samples"]),
            unit="ms",
        ),
        "recall.balanced.degradation_rate": _check(
            observed=_rate(degraded_balanced, balanced_samples),
            operator="<=",
            budget=_number(
                budgets["balanced_recall"]["degradation_rate_max"]
            ),
            samples=balanced_samples,
            required_samples=_integer(
                budgets["balanced_recall"]["min_samples"]
            ),
            unit="ratio",
        ),
        "capture.accepted_rate": _check(
            observed=_rate(accepted, capture_samples),
            operator=">=",
            budget=_number(budgets["capture"]["accepted_rate_min"]),
            samples=capture_samples,
            required_samples=_integer(budgets["capture"]["min_samples"]),
            unit="ratio",
        ),
    }
    summary = {
        state: sum(check["state"] == state for check in checks.values())
        for state in ("passing", "failing", "insufficient_data")
    }
    if summary["failing"]:
        status = "failing"
    elif summary["insufficient_data"]:
        status = "insufficient_data"
    else:
        status = "passing"
    return {
        "policy_version": policy["policy_version"],
        "metrics_schema_version": policy["metrics_schema_version"],
        "status": status,
        "checks": checks,
        "summary": summary,
    }


def _check(
    *,
    observed: float,
    operator: str,
    budget: float,
    samples: int,
    required_samples: int,
    unit: str,
) -> dict[str, Any]:
    if samples < required_samples:
        state = "insufficient_data"
    elif (operator == "<=" and observed <= budget) or (
        operator == ">=" and observed >= budget
    ):
        state = "passing"
    else:
        state = "failing"
    return {
        "state": state,
        "observed": observed,
        "operator": operator,
        "budget": budget,
        "samples": samples,
        "required_samples": required_samples,
        "unit": unit,
    }


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _validate_budget_fields(value: Any, expected: set[str]) -> None:
    if not isinstance(value, dict) or set(value) != expected:
        raise ValueError("SLO budget fields do not match schema v1")
    for key, item in value.items():
        if key == "accepted_outcomes":
            continue
        if (
            isinstance(item, bool)
            or not isinstance(item, (int, float))
            or item <= 0
        ):
            raise ValueError(f"SLO budget is invalid: {key}")


def _integer(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _number(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _rate(numerator: int, denominator: int) -> float:
    if denominator < 1:
        return 0.0
    return round(numerator / denominator, 6)
