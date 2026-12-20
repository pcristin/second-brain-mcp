"""Stable connector receipts and save-classification projection."""
from typing import Any
from .triage_save_events import with_classification


def event_result(
    event: dict[str, Any],
    *,
    outcome: str,
    quarantine_reason: str = "",
    event_path: str = "",
    raw_path: str = "",
    summary_path: str = "",
    commit: dict[str, Any] | None = None,
    embedding_refresh: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return with_classification({
        "event_key": event["event_key"],
        "connector": event["connector"],
        "event_id": event["event_id"],
        "payload_hash": event["payload_hash"],
        "outcome": outcome,
        "quarantine_reason": quarantine_reason,
        "event_path": event_path,
        "raw_path": raw_path,
        "summary_path": summary_path,
        "commit": commit or {},
        "embedding_refresh": embedding_refresh or {},
    })


def replay_result(
    identity: dict[str, str],
    *,
    outcome: str,
    reason: str = "",
    event_path: str = "",
    raw_path: str = "",
    summary_path: str = "",
    commit: dict[str, Any] | None = None,
    embedding_refresh: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return with_classification({
        "event_key": identity["event_key"],
        "connector": identity["connector"],
        "event_id": identity["event_id"],
        "outcome": outcome,
        "reason": reason,
        "event_path": event_path,
        "raw_path": raw_path,
        "summary_path": summary_path,
        "commit": commit or {},
        "embedding_refresh": embedding_refresh or {},
    })
