"""Compose independently diagnosed MCP subsystem health."""
from typing import Any
from .health_context import HealthReportContext
from . import ops_status
from .health_policy import classify_health, health_attention
from .vault_support import DEFAULT_RERANK_LIMIT


def health_status(context: HealthReportContext) -> dict[str, Any]:
    triage = context.triage()
    embedding = context.embedding()
    retrieval = context.retrieval()
    metrics = context.metrics()
    backup = context.backup()
    connector_events = context.connector()
    lifecycle = context.lifecycle()
    expiry_candidates = lifecycle.pop("expiry_candidates", [])
    memory_intelligence = {
        **lifecycle,
        "expiry_candidate_count": len(expiry_candidates),
    }
    try:
        candidate_limit = context.candidate_limit()
    except ValueError:
        candidate_limit = DEFAULT_RERANK_LIMIT
    reranker = {
        "enabled": context.rerank_enabled(),
        "available": bool(context.provider_enabled),
        "candidate_limit": candidate_limit,
        "recent_outcomes": dict(metrics.get("reranker", {})),
    }
    from . import local_reranker
    if local_reranker.directory() and reranker["enabled"] and context.provider_enabled:
        reranker["balanced_local"] = local_reranker.status()
        if reranker["balanced_local"]["ready"] is False:
            reranker["available"] = False
    recent_errors = context.recent_errors(metrics)
    ok = (
        bool(retrieval.get("fresh"))
        and int(embedding.get("pending_embeddings", 0)) == 0
        and not embedding.get("missing_config")
        and (not backup.get("configured") or bool(backup.get("ok")))
        and bool(connector_events["ok"])
    )
    public_health = classify_health(
        retrieval_available=bool(retrieval.get("available")),
        retrieval_fresh=bool(retrieval.get("fresh")),
        pending_embeddings=int(embedding.get("pending_embeddings", 0)),
        missing_config=bool(embedding.get("missing_config")),
        backup=backup,
        slo_status=str(metrics.get("slo", {}).get("status") or "unknown"),
        connector_ok=bool(connector_events["ok"]),
    )
    public_health["reasons"].extend(triage["reasons"])
    if reranker.get("balanced_local", {}).get("ready") is False:
        public_health["reasons"].append("local_reranker_unavailable")
        ok = False
    if public_health["reasons"] and public_health["status"] == "healthy":
        public_health["status"] = "degraded"
    return {
        "ok": ok and triage["ok"],
        **public_health,
        "attention": health_attention(public_health['reasons'], embedding['embedding_queue']),
        "triage": triage,
        "service": {
            "write_enabled": context.write_enabled,
            "openai_enabled": context.provider_enabled,
        },
        "retrieval": retrieval,
        "vectors": {
            "model": embedding["model"],
            "dimensions": embedding["dimensions"],
            "lineage": embedding["lineage"],
            "cache_entries": embedding["cache_entries"],
            "incompatible_cache_entries": embedding[
                "incompatible_cache_entries"
            ],
            "chunk_count": embedding["chunk_count"],
            "matching_embeddings": embedding["matching_embeddings"],
            "pending_embeddings": embedding["pending_embeddings"],
            "missing_config": embedding["missing_config"],
        },
        "auto_reindex": embedding["auto_reindex"],
        "embedding_queue": embedding["embedding_queue"],
        "metrics": {
            "http_requests": metrics["http_requests"],
            "tool_calls": metrics["tool_calls"],
            "embedding_reindexes": metrics["embedding_reindexes"],
            "eval_runs": metrics["eval_runs"],
            "jev": metrics["jev"],
        },
        "reliability": ops_status.p0_reliability_status(metrics),
        "reranker": reranker,
        "capabilities": context.capabilities(),
        "memory_intelligence": memory_intelligence,
        "connector_events": connector_events,
        "backup": backup,
        "recent_errors": recent_errors,
    }
