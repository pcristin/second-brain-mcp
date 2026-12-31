"""Allowlisted setup and index diagnostics. Never serialize a raw health probe."""

from importlib.metadata import PackageNotFoundError, version
import os
import re
import sqlite3
import sys

from .backup_export import _directory
from .diagnostic_snapshot import index_snapshot, slo_status
from .health_policy import classify_health, health_attention
from .provider_config import EmbeddingConfiguration, ProviderPolicy
from .runtime_config import enabled as setting_enabled
from .vault_support import SERVER_VERSION


STEPS = {
    "index_fresh": "Use the current local index.",
    "index_missing": "Check the vault selection and whether local indexing has run yet.",
    "index_unavailable": "Recheck the index during an idle period and keep the original files intact.",
    "retrieval_stale": "Check the last local index refresh before relying on search.",
    "provider_disabled": "Use local search. No provider is needed.",
    "provider_config_invalid": "Check embedding settings privately against the configuration guide.",
    "embedding_config_missing": "Check whether provider indexing was intended before changing settings.",
    "vectors_pending": "Check whether background indexing is configured for this installation.",
    "queue_progressing": "Wait for the current batch or scheduled retry and recheck.",
    "queue_stalled": "Inspect worker status locally before retrying.",
    "queue_failed": "Review the last failed batch privately before retrying.",
    "slo_insufficient_data": "Wait for normal use to supply more samples.",
    "slo_status_unknown": "Check local metrics availability before interpreting performance.",
    "slo_failing": "Review the failed performance checks locally.",
}
COUNTS = ("documents", "chunks", "pending_embeddings", "queued", "running", "retry_wait", "failed")


def _sdk_version():
    try:
        value = version("mcp")
    except PackageNotFoundError:
        return "unknown"
    return value if re.fullmatch(r"[0-9]{1,4}(\.[0-9]{1,4}){2}", value) else "unknown"


def report(root, *, transport, write=False):
    with _directory(root / "wiki"):
        pass
    http = transport == "http"
    enabled = http and setting_enabled(os.environ, "SECOND_BRAIN_MCP_ENABLE_OPENAI")
    writable = setting_enabled(os.environ, "SECOND_BRAIN_MCP_ENABLE_WRITE") if http else write
    lineage = None
    reasons = []
    if enabled:
        try:
            lineage = EmbeddingConfiguration().lineage()
        except ValueError:
            reasons.append("provider_config_invalid")
    else:
        reasons.append("provider_disabled")
    missing = (enabled and not os.environ.get("OPENAI_API_KEY")) or (
        http and not enabled and ProviderPolicy.auto_mode() == "openai"
    )
    try:
        index, counts, queue = index_snapshot(root, lineage)
    except (ValueError, OSError, sqlite3.Error, OverflowError):
        index, counts, queue = "unavailable", {}, {}
    try:
        slo = slo_status(root)
    except (ValueError, OSError, KeyError, TypeError, OverflowError, RecursionError):
        slo = "unknown"

    # Scope is setup and indexing. Exclude unrelated backup or connector
    # reports, which can include caller-supplied reasons.
    health = classify_health(
        retrieval_available=index in {"fresh", "stale"}, retrieval_fresh=index == "fresh",
        pending_embeddings=counts.get("pending_embeddings", 0), missing_config=missing,
        backup={}, connector_ok=True, slo_status=slo,
    )
    if not health["available"]:
        reasons.append("index_" + index)
        if missing:
            reasons.append("embedding_config_missing")
        if slo in {"failing", "unknown"}:
            reasons.append("slo_failing" if slo == "failing" else "slo_status_unknown")
    else:
        reasons.extend(health["reasons"])
    if slo == "insufficient_data":
        reasons.append("slo_insufficient_data")
    attention = health_attention(reasons, queue if counts.get("pending_embeddings") else {})
    if "vectors_pending" in reasons:
        if "vectors_pending" in attention["recovering_reasons"]:
            code = "queue_progressing"
        elif queue.get("latest") == "failed":
            code = "queue_failed"
        elif any(queue.get(state) for state in ("queued", "running", "retry_wait")):
            code = "queue_stalled"
        else:
            code = "vectors_pending"
        reasons[reasons.index("vectors_pending")] = code
    if not reasons:
        reasons.append("index_fresh")
    if any(r not in {"provider_disabled", "index_fresh"} for r in attention["actionable_reasons"]):
        status = "attention"
    elif attention["recovering_reasons"]:
        status = "recovering"
    elif "slo_status_unknown" in reasons:
        status = "unverified"
    else:
        status = "healthy"

    return {
        "schema_version": 1,
        "versions": {
            "server": SERVER_VERSION,
            "mcp": _sdk_version(),
            "python": ".".join(map(str, sys.version_info[:3])),
            "sqlite": sqlite3.sqlite_version,
        },
        "transport": "http" if http else "stdio",
        "access": "read_write" if writable else "read_only",
        "provider": "enabled" if enabled else "disabled",
        "index": index,
        "counts": {key: counts.get(key) for key in COUNTS},
        "status": status,
        "reasons": reasons,
        "next_steps": [STEPS[code] for code in reasons],
    }
