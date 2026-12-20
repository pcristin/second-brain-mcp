"""Operational status helpers for local service automation."""

from __future__ import annotations

import subprocess
from typing import Any, Callable


EMBEDDING_WORKER_TIMER_UNIT = "second-brain-embedding-worker.timer"


SystemctlRunner = Callable[[str, str], dict[str, str | bool]]


def p0_reliability_status(metrics: dict[str, Any]) -> dict[str, Any]:
    """Return private-safe capture and recall summaries for health checks."""
    return _scalar_mapping(
        {
            "metrics_schema_version": metrics.get("schema_version"),
            "slo": metrics.get("slo", {}),
            "traffic_windows": metrics.get("traffic_windows", {}),
            "latency": metrics.get("latency", {}),
            "capture_outcomes": metrics.get("capture_outcomes", {}),
            "recall_degradations": metrics.get("recall_degradations", {}),
            "query_cache": metrics.get("query_cache", {}),
            "reranker": metrics.get("reranker", {}),
        }
    )


def _scalar_mapping(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _scalar_mapping(item)
            for key, item in value.items()
            if isinstance(item, dict)
            or isinstance(item, (str, int, float, bool))
            or item is None
        }
    return value


def auto_reindex_disabled_reason(
    mode: str,
    enqueue_enabled: bool,
    worker_status: dict[str, Any],
    sync_enabled: bool = False,
) -> str:
    if mode != "openai":
        return "mode_disabled"
    if not enqueue_enabled:
        return "openai_disabled"
    if sync_enabled:
        return ""
    if not worker_status.get("available"):
        return "worker_unavailable"
    if not worker_status.get("enabled"):
        return "worker_disabled"
    if not worker_status.get("active"):
        return "worker_inactive"
    return "unknown"


def auto_reindex_status(
    mode: str,
    openai_enabled: bool,
    limit: int,
    worker_status: dict[str, Any] | None = None,
    sync_enabled: bool = False,
) -> dict[str, Any]:
    local_enabled = False
    enqueue_enabled = mode == "openai" and openai_enabled
    if worker_status is None:
        worker_status = (
            embedding_worker_status()
            if enqueue_enabled
            else {
                "required": mode == "openai",
                "available": False,
                "active": False,
                "enabled": False,
                "unit": EMBEDDING_WORKER_TIMER_UNIT,
                "status": "not_required" if mode != "openai" else "openai_disabled",
            }
        )
    worker_enabled = bool(worker_status.get("active")) and bool(worker_status.get("enabled"))
    enabled = enqueue_enabled and (sync_enabled or worker_enabled)
    return {
        "mode": mode,
        "enabled": enabled,
        "enqueue_enabled": enqueue_enabled,
        "sync_enabled": sync_enabled,
        "local_enabled": local_enabled,
        "limit": limit,
        "worker": worker_status,
        "disabled_reason": ""
        if enabled
        else auto_reindex_disabled_reason(mode, enqueue_enabled, worker_status, sync_enabled=sync_enabled),
    }


def embedding_worker_status(
    unit: str = EMBEDDING_WORKER_TIMER_UNIT,
    systemctl: SystemctlRunner | None = None,
) -> dict[str, Any]:
    runner = systemctl or systemctl_state
    active = runner("is-active", unit)
    enabled = runner("is-enabled", unit)
    return {
        "required": True,
        "available": active["available"] and enabled["available"],
        "active": active["state"] == "active",
        "enabled": enabled["state"] == "enabled",
        "unit": unit,
        "status": embedding_worker_summary(active, enabled),
        "active_state": active["state"],
        "enabled_state": enabled["state"],
    }


def embedding_worker_summary(active: dict[str, str | bool], enabled: dict[str, str | bool]) -> str:
    if not active["available"] or not enabled["available"]:
        return "unknown"
    if enabled["state"] != "enabled":
        return "disabled"
    if active["state"] != "active":
        return "inactive"
    return "active"


def systemctl_state(command: str, unit: str) -> dict[str, str | bool]:
    try:
        result = subprocess.run(
            ["systemctl", command, unit],
            text=True,
            capture_output=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"available": False, "state": "unknown", "error": str(exc)}
    output = (result.stdout or result.stderr or "").strip().splitlines()
    state = output[0].strip() if output else "unknown"
    if result.returncode == 0:
        return {"available": True, "state": state}
    unavailable_markers = ("Failed to connect to bus", "System has not been booted with systemd")
    available = not any(marker in (result.stderr or "") for marker in unavailable_markers)
    return {"available": available, "state": state or "unknown", "error": (result.stderr or "").strip()}
