"""Named subsystem inputs for health composition; no application facade."""
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class HealthReportContext:
    write_enabled: bool
    provider_enabled: bool
    triage: Callable[[], dict]
    embedding: Callable[[], dict]
    retrieval: Callable[[], dict]
    metrics: Callable[[], dict]
    backup: Callable[[], dict]
    connector: Callable[[], dict]
    lifecycle: Callable[[], dict]
    candidate_limit: Callable[[], int]
    rerank_enabled: Callable[[], bool]
    recent_errors: Callable[[dict], list[dict]]
    capabilities: Callable[[], dict]
