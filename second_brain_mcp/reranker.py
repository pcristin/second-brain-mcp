"""Strict, bounded, privacy-safe reranking orchestration."""

from __future__ import annotations

import inspect
import json
import math
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from .provider_scheduler import ProviderBusyError, ProviderDeadlineError


RerankCall = Callable[..., list[dict[str, Any]]]
FAILURE_CODES = {
    "",
    "api_error",
    "invalid_json",
    "invalid_schema",
    "incomplete_scores",
    "deadline_exhausted",
    "provider_busy",
    "local_unavailable",
    "disabled",
}


@dataclass(frozen=True)
class RerankResult:
    scores: dict[str, float]
    status: str
    failure_code: str = ""
    attempts: int = 0

    def __repr__(self) -> str:
        return (
            "RerankResult("
            f"scores={self.scores!r}, status={self.status!r}, "
            f"failure_code={self.failure_code!r}, attempts={self.attempts!r})"
        )


class RerankedItems(list[dict[str, Any]]):
    """List-compatible rerank output carrying private-safe diagnostics."""

    def __init__(
        self,
        items: Iterable[dict[str, Any]],
        *,
        status: str,
        failure_code: str = "",
        attempts: int = 0,
    ) -> None:
        super().__init__(items)
        self.rerank_status = status
        self.rerank_failure_code = failure_code
        self.rerank_attempts = attempts
        self.replay = None
        self.route = ""


def rerank_schema(count: int) -> dict[str, Any]:
    scores = {
        str(i+1): {"type":"number","minimum":0,"maximum":1}
        for i in range(count)
    }
    return {"type":"object","properties":scores,"required":list(scores),"additionalProperties":False}


def numbered_scores(text: str, paths: list[str]) -> list[dict[str, Any]]:
    """Bind an unordered score object to this attempt's ordered evidence only."""
    def unique(pairs):
        values = dict(pairs)
        if len(values) != len(pairs):
            raise ValueError("duplicate rerank ID")
        return values

    scores = json.loads(text, object_pairs_hook=unique)
    ids = {str(i+1): path for i, path in enumerate(paths)}
    if not isinstance(scores, dict) or not scores.keys() <= ids.keys():
        raise ValueError("invalid rerank IDs")
    if not all(type(value) in (float,int) and 0 <= value <= 1 for value in scores.values()):
        raise ValueError("invalid relevance score")
    # Missing rows remain absent for the existing bounded partial retry.
    return [{"path":path,"score":scores[i]} for i,path in ids.items() if i in scores]


def validate_rerank_rows(
    rows: Any,
    allowed_paths: set[str],
) -> tuple[dict[str, float], set[str], str]:
    if not isinstance(rows, list):
        return {}, set(allowed_paths), "invalid_schema"
    scores: dict[str, float] = {}
    invalid = False
    seen: set[str] = set()
    for item in rows:
        if not isinstance(item, dict) or set(item) != {"path", "score"}:
            invalid = True
            continue
        path = item.get("path")
        if (
            not isinstance(path, str)
            or path not in allowed_paths
            or path in seen
        ):
            invalid = True
            continue
        seen.add(path)
        value = item.get("score")
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(float(value))
            or not 0.0 <= float(value) <= 1.0
        ):
            invalid = True
            continue
        scores[path] = float(value)
    missing = set(allowed_paths) - set(scores)
    if invalid:
        return {}, set(allowed_paths), "invalid_schema"
    if missing:
        return scores, missing, "incomplete_scores"
    return scores, set(), ""


def run_reranker(
    rerank: RerankCall,
    query: str,
    candidates: list[dict[str, Any]],
    models: Iterable[str],
    *,
    deadline_seconds: float,
) -> RerankResult:
    allowed = {
        str(candidate.get("path", ""))
        for candidate in candidates
        if str(candidate.get("path", ""))
    }
    if not allowed:
        return RerankResult({}, "disabled", "disabled", 0)
    deadline = time.monotonic() + max(0.0, float(deadline_seconds))
    attempts = 0
    last_failure = "api_error"
    for model in dict.fromkeys(str(value) for value in models if str(value)):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return RerankResult({}, "degraded", "deadline_exhausted", attempts)
        try:
            attempts += 1
            rows = _invoke(rerank, query, candidates, model, remaining)
        except ProviderBusyError:
            return RerankResult({}, "degraded", "provider_busy", attempts)
        except ProviderDeadlineError:
            return RerankResult({}, "degraded", "deadline_exhausted", attempts)
        except json.JSONDecodeError:
            last_failure = "invalid_json"
            continue
        except Exception:
            last_failure = "api_error"
            continue
        scores, missing, failure = validate_rerank_rows(rows, allowed)
        if not missing and scores:
            return RerankResult(scores, "succeeded", "", attempts)
        if not scores and failure == "invalid_schema":
            last_failure = failure
            continue
        if scores and missing:
            missing_candidates = [
                candidate
                for candidate in candidates
                if str(candidate.get("path", "")) in missing
            ]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return RerankResult(
                    scores,
                    "partial",
                    "incomplete_scores",
                    attempts,
                )
            try:
                attempts += 1
                retry_rows = _invoke(
                    rerank,
                    query,
                    missing_candidates,
                    model,
                    remaining,
                )
            except ProviderBusyError:
                return RerankResult(
                    scores,
                    "partial",
                    "provider_busy",
                    attempts,
                )
            except ProviderDeadlineError:
                return RerankResult(
                    scores,
                    "partial",
                    "deadline_exhausted",
                    attempts,
                )
            except Exception:
                return RerankResult(
                    scores,
                    "partial",
                    "incomplete_scores",
                    attempts,
                )
            recovered, still_missing, _ = validate_rerank_rows(
                retry_rows,
                missing,
            )
            scores.update(recovered)
            if not still_missing:
                return RerankResult(
                    scores,
                    "partial_recovered",
                    "",
                    attempts,
                )
            return RerankResult(
                scores,
                "partial",
                "incomplete_scores",
                attempts,
            )
        last_failure = failure or last_failure
    return RerankResult({}, "degraded", last_failure, attempts)


def _invoke(
    rerank: RerankCall,
    query: str,
    candidates: list[dict[str, Any]],
    model: str,
    timeout_seconds: float,
) -> list[dict[str, Any]]:
    parameters = inspect.signature(rerank).parameters
    if "timeout_seconds" in parameters:
        return rerank(
            query,
            candidates,
            model,
            timeout_seconds=max(0.0, timeout_seconds),
        )
    return rerank(query, candidates, model)
