"""Pure planning policy for bounded, adaptive recall reranking."""

from __future__ import annotations

from dataclasses import dataclass


DEFAULT_RERANK_CANDIDATE_CAP = 6
DEFAULT_BALANCED_TARGET_SECONDS = 4.75
DEFAULT_RERANK_STAGE_CAP_SECONDS = 3.5
# The local model benchmark measured mini p95 near 1.5s. Shorter
# attempts spend latency on a provider call unlikely to finish.
DEFAULT_RERANK_MINIMUM_BUDGET_SECONDS = 1.5
BALANCED_HARD_DEADLINE_SECONDS = 8.0


@dataclass(frozen=True)
class RerankPlan:
    candidate_limit: int
    timeout_seconds: float
    should_rerank: bool
    reason: str
    limiting_budget: str = "none"


def plan_rerank(
    *,
    requested_limit: int,
    available_candidates: int,
    elapsed_seconds: float,
    hard_remaining_seconds: float,
    candidate_cap: int = DEFAULT_RERANK_CANDIDATE_CAP,
    target_seconds: float = DEFAULT_BALANCED_TARGET_SECONDS,
    stage_cap_seconds: float = DEFAULT_RERANK_STAGE_CAP_SECONDS,
    minimum_budget_seconds: float = DEFAULT_RERANK_MINIMUM_BUDGET_SECONDS,
) -> RerankPlan:
    """Plan a provider call without clocks or side effects."""
    available = max(0, int(available_candidates))
    requested = max(1, int(requested_limit))
    cap = max(2, min(int(candidate_cap), 20))
    candidate_limit = min(available, cap, max(2, requested * 2))
    if available < 2:
        return RerankPlan(
            candidate_limit=candidate_limit,
            timeout_seconds=0.0,
            should_rerank=False,
            reason="insufficient_candidates",
            limiting_budget="none",
        )

    hard_remaining = max(0.0, float(hard_remaining_seconds))
    target_remaining = max(
        0.0,
        float(target_seconds) - max(0.0, float(elapsed_seconds)),
    )
    stage_cap = max(0.0, float(stage_cap_seconds))
    limits = {
        "hard_deadline": hard_remaining,
        "target_latency": target_remaining,
        "stage_cap": stage_cap,
    }
    limiting_budget = min(limits, key=limits.get)
    timeout = limits[limiting_budget]
    minimum = max(0.0, float(minimum_budget_seconds))
    if timeout < minimum:
        return RerankPlan(
            candidate_limit=candidate_limit,
            timeout_seconds=timeout,
            should_rerank=False,
            reason="budget_exhausted",
            limiting_budget=limiting_budget,
        )
    return RerankPlan(
        candidate_limit=candidate_limit,
        timeout_seconds=timeout,
        should_rerank=True,
        reason="planned",
        limiting_budget=limiting_budget,
    )
