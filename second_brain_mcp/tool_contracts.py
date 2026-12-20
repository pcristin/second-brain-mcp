"""Structured-output contracts and normalization for MCP tools."""

from __future__ import annotations

from typing import Any

from .connector_tool_contracts import (
    CONNECTOR_EVENT_STATUS_SCHEMA,
    INGEST_CONNECTOR_EVENT_SCHEMA,
    REPLAY_CONNECTOR_EVENT_SCHEMA,
)
from .tool_contracts_updates import UPDATE_TOOL_OUTPUT_SCHEMAS
from .tool_contracts_triage import TRIAGE_OUTPUT_SCHEMAS
from .tool_catalog_verification import LOCAL_REVIEW_SCHEMA, LOCAL_SELECTION_SCHEMA, VERIFICATION_OUTPUT_SCHEMA, VERIFY_TOOL_SCHEMA
from .judgment_contracts import ANSWER_VERIFICATION_SCHEMA, NOVELTY_GUIDANCE_SCHEMA
from .tool_contracts_gardening import (
    CONNECTION_GUIDANCE_SCHEMA,
    GARDENING_OUTPUT_SCHEMAS,
)

LIST_RESULT_TOOLS = {
    "search_wiki",
    "search_sources",
    "list_recent",
    "lint_vault",
    "semantic_search_wiki",
}


def _array(items: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"type": "array", "items": items or {}}


def _strict_object(
    properties: dict[str, Any],
    required: list[str],
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _fields(
    required: tuple[str, ...],
    optional: tuple[str, ...] = (),
) -> dict[str, Any]:
    return _strict_object(
        {name: {} for name in (*required, *optional)},
        list(required),
    )


SEARCH_RESULT_SCHEMA = _strict_object(
    {
        "path": {"type": "string"},
        "title": {"type": "string"},
        "score": {"type": "number"},
        "snippets": _array(
            _strict_object(
                {
                    "line": {"type": "integer"},
                    "text": {"type": "string"},
                },
                ["line", "text"],
            )
        ),
        "matches": _array({"type": "string"}),
    },
    ["path", "title", "score", "snippets", "matches"],
)

RECENT_RESULT_SCHEMA = _strict_object(
    {
        "path": {"type": "string"},
        "mtime": {"type": "number"},
        "title": {"type": "string"},
    },
    ["path", "mtime", "title"],
)

SEMANTIC_RESULT_SCHEMA = _strict_object(
    {
        "path": {"type": "string"},
        "title": {"type": "string"},
        "snippet": {"type": "string"},
        "score": {"type": "number"},
        "rank_signals": _array({"type": "string"}),
        "rerank_score": {"type": "number"},
    },
    ["path", "title", "snippet", "score", "rank_signals"],
)

REVIEW_ITEM_SCHEMA = _strict_object(
    {
        "review_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "review_id": {"type": "string", "pattern": "^[0-9a-f]{16}$"},
        "title": {"type": "string"},
        "created_at": {"type": "string"},
        "status": {"type": "string"},
        "privacy": {"type": "string"},
        "context": {"type": "string"},
        "routing_reasons": _array({"type": "string"}),
        "confidence": {"type": "string"},
        "provenance": {"type": "string"},
    },
    [
        "review_id", "title", "created_at", "status", "privacy", "context",
        "routing_reasons", "confidence", "provenance",
    ],
)


from .tool_catalog_workflow import WORKFLOW_OUTPUT_SCHEMAS

OBJECT_CONTRACTS: dict[str, dict[str, Any]] = {
    **WORKFLOW_OUTPUT_SCHEMAS,
    **TRIAGE_OUTPUT_SCHEMAS,
    "verify_answer": VERIFY_TOOL_SCHEMA,
    **UPDATE_TOOL_OUTPUT_SCHEMAS,
    **GARDENING_OUTPUT_SCHEMAS,
    "list_reviews": _strict_object(
        {
            "inbox": {"type": "string"},
            "resolved": {"type": "string"},
            "items": _array(REVIEW_ITEM_SCHEMA),
            "total": {"type": "integer", "minimum": 0},
            "next_cursor": {"type": "string"},
            "queue_fingerprint": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            "status": {"type": "string", "enum": ["ok", "stale_cursor"]},
        },
        [
            "inbox", "resolved", "items", "total", "next_cursor",
            "queue_fingerprint", "status",
        ],
    ),
    "embedding_status": _fields(
        (
            "openai_enabled",
            "model",
            "dimensions",
            "lineage",
            "cache_path",
            "cache_entries",
            "incompatible_cache_entries",
            "chunk_count",
            "matching_embeddings",
            "pending_embeddings",
            "auto_reindex",
            "embedding_queue",
            "missing_config",
        )
    ),
    "metrics_status": _fields(
        (
            "schema_version",
            "http_requests",
            "tool_calls",
            "writes",
            "embedding_reindexes",
            "eval_runs",
            "capture_outcomes",
            "connector_events",
            "recall_degradations",
            "query_cache",
            "reranker",
            "latency",
            "metrics_path",
            "jev",
            "recent_events",
            "recent_errors",
            "current_release", "historical", "traffic_windows",
            "slo",
        )
    ),
    "health_status": _fields(
        (
            "ok",
            "status",
            "available",
            "reasons",
            "service",
            "retrieval",
            "vectors",
            "auto_reindex",
            "embedding_queue",
            "metrics",
            "reliability",
            "reranker",
            "memory_intelligence",
            "capabilities",
            "connector_events",
            "backup",
            "recent_errors",
            "triage",
            "attention",
        )
    ),
    "rebuild_retrieval_index": _fields(
        (
            "documents",
            "chunks",
            "entities",
            "entity_links",
            "memory_graph",
            "cache_path",
        )
    ),
    "hybrid_search_wiki": _fields(
        ("mode", "results"),
        ("reason",),
    ),
    "recall_context": _fields(
        (
            "mode",
            "query",
            "recommended_context",
            "recent_context",
            "related_context",
            "missing_signals",
            "mode_requested",
            "mode_used",
            "degraded",
            "degraded_reasons",
            "stage_timings_ms",
            "cache_status",
            "rerank_status",
            "rerank_failure_code",
            "rerank_attempts",
        ),
        ("scope", "temporal_as_of", "conflicts", "temporal_warnings", "verification", "attributed_context", "attributed_context_status",
         "attributed_source_context", "attributed_source_status", "retrieval_selection"),
    ),
    "answer_context": _fields(
        (
            "mode", "query", "status", "missing_context",
            "answer",
            "citations",
            "top_candidate_paths",
            "missing_signals",
        ),
        ("verification", "unchecked_citations", "as_of", "local_review", "local_selection")
    ),
    "reindex_embeddings": _fields(
        (
            "indexed",
            "reused",
            "updated",
            "removed",
            "failed",
            "failures",
            "remaining",
            "model",
            "dimensions",
            "lineage",
            "cache_path",
        )
    ),
    "reindex_pending_embeddings": _fields(
        (
            "indexed",
            "pending_before",
            "updated",
            "failed",
            "failures",
            "remaining",
            "model",
            "dimensions",
            "lineage",
            "superseded_jobs",
            "index_refresh",
            "cache_path",
        ),
        ("retryable_failures", "failure_code", "retry_after_seconds"),
    ),
    "drain_embedding_queue": _fields(
        ("processed", "jobs", "queue")
    ),
    "draft_concepts_from_source": _fields(
        (
            "mode",
            "review_required",
            "route",
            "concepts",
            "facts",
            "links",
        ),
        ("routed",),
    ),
    "save_memory": _fields(
        ("path", "commit"),
        ("duplicate_of", "embedding_refresh"),
    ),
    "ingest_source": _strict_object(
        {
            "raw_path": {"type": "string"},
            "summary_path": {"type": "string"},
            "source_uri": {"type": "string"},
            "source_type": {"type": "string"},
            "privacy": {"type": "string"},
            "content_hash": {"type": "string"},
            "review_required": {"type": "boolean"},
            "review": _strict_object(
                {
                    "path": {"type": "string"},
                    "review_id": {"type": "string", "pattern": "^[0-9a-f]{16}$"},
                    "status": {"type": "string", "enum": ["unresolved"]},
                    "reason": {"type": "string"},
                    "summary_path": {"type": "string"},
                },
                ["path", "review_id", "status", "reason", "summary_path"],
            ),
            "commit": {},
            "embedding_refresh": {},
            "connection_guidance": CONNECTION_GUIDANCE_SCHEMA,
            "novelty_guidance": NOVELTY_GUIDANCE_SCHEMA,
        },
        [
            "raw_path",
            "summary_path",
            "source_uri",
            "source_type",
            "privacy",
            "content_hash",
            "review_required",
            "review",
            "commit",
            "embedding_refresh",
        ],
    ),
    "ingest_connector_event": INGEST_CONNECTOR_EVENT_SCHEMA,
    "connector_event_status": CONNECTOR_EVENT_STATUS_SCHEMA,
    "replay_connector_event": REPLAY_CONNECTOR_EVENT_SCHEMA,
    "append_review": _fields(("path", "review_id", "commit")),
    "resolve_review": _fields(("path", "commit")),
    "promote_review_to_memory": _fields(
        (
            "memory_path",
            "review_path",
            "memory_commit",
            "review_commit",
            "embedding_refresh",
        )
    ),
    "capture_memory": _fields(
        ("outcome", "degraded", "degraded_reasons"),
        (
            "action",
            "path",
            "page_type",
            "status",
            "privacy",
            "confidence",
            "review_required",
            "decision_reason",
            "warnings",
            "routing_reasons",
            "duplicate_candidates",
            "contradiction_candidates",
            "capture_assessment",
            "recording", "verification", "requested_action", "retrieval",
            "error_code", "failure_stage", "retryable", "retry_instruction",
            "commit",
            "field",
            "error",
            "review_path",
            "review_title",
            "embedding_refresh",
            "deprecations",
        ),
    ),
    "query_memory_graph": _fields(
        ("claims", "relationships", "coverage")
    ),
    "memory_lifecycle_status": _fields(
        (
            "retention",
            "expiry_candidates",
            "claims",
            "entities",
            "provenance",
            "lifecycle_events",
            "tombstones",
            "trust_zones",
            "typed_edges",
            "temporal_claims",
        )
    ),
    "consolidate_memories": _fields(
        ("path", "commit", "target_path", "sources_marked", "changed_paths"),
        ("duplicate_of", "embedding_refresh", "index_refresh", "outcome", "operation_id", "undo_id", "conflicts"),
    ),
    "retract_memory": _fields(
        ("path", "action", "changed_paths", "commit", "index_refresh")
    ),
    "restore_memory": _fields(
        ("path", "action", "changed_paths", "commit", "index_refresh")
    ),
    "forget_memory": _fields(
        ("path", "protected"),
        (
            "requires_confirmation",
            "confirmation_digest",
            "action",
            "changed_paths",
            "commit",
            "index_refresh",
        ),
    ),
}

OBJECT_CONTRACTS['recall_context']['properties']['verification'] = VERIFICATION_OUTPUT_SCHEMA
OBJECT_CONTRACTS['answer_context']['properties']['verification'] = ANSWER_VERIFICATION_SCHEMA
OBJECT_CONTRACTS['answer_context']['properties']['local_review'] = LOCAL_REVIEW_SCHEMA
OBJECT_CONTRACTS['answer_context']['properties']['local_selection'] = LOCAL_SELECTION_SCHEMA
from .catalog_discovery import CATALOG_OUTPUT_SCHEMA
from .tool_commitments import HINT, OUTPUT as COMMITMENT_OUTPUT, TASK_OUTPUT, note_effects
OBJECT_CONTRACTS['list_commitments'] = COMMITMENT_OUTPUT
OBJECT_CONTRACTS['manage_task'] = TASK_OUTPUT
for _name in ('save_memory','capture_memory'): OBJECT_CONTRACTS[_name]['properties']['commitment_hint'] = HINT
OBJECT_CONTRACTS['get_memory_catalog'] = CATALOG_OUTPUT_SCHEMA
from .personal_contracts import extend_contracts
extend_contracts(OBJECT_CONTRACTS)

def output_schema_for(name: str) -> dict[str, Any]:
    """Return the structured-output schema for one catalog tool."""

    if name in {"search_wiki", "search_sources"}:
        return _strict_object(
            {"items": _array(SEARCH_RESULT_SCHEMA),
             "total": {"type":"integer","minimum":0}, "next_cursor": {"type":"string"},
             "snapshot_sha256": {"type":"string","pattern":"^[0-9a-f]{64}$"},
             "candidate_limit": {"type":"integer"}, "status": {"type":"string","enum":["ok","stale_cursor"]}},
            ["items"],
        )
    if name == "list_recent":
        return _strict_object(
            {"items": _array(RECENT_RESULT_SCHEMA)},
            ["items"],
        )
    if name == "lint_vault":
        return _strict_object(
            {
                "items": _array(
                    {
                        "type": "object",
                        "additionalProperties": True,
                    }
                )
            },
            ["items"],
        )
    if name == "semantic_search_wiki":
        return _strict_object(
            {"items": _array(SEMANTIC_RESULT_SCHEMA)},
            ["items"],
        )
    if name == "read_page":
        from .evidence_inspection_contracts import PAGE_SPANS_SCHEMA
        return _strict_object(
            {
                "content": {"type": "string"},
                "content_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                "spans": PAGE_SPANS_SCHEMA,
            },
            ["content", "content_sha256"],
        )
    try:
        return OBJECT_CONTRACTS[name]
    except KeyError as exc:
        raise ValueError(f"missing output contract for tool: {name}") from exc


from .evidence_inspection_contracts import CAPTURE_EVIDENCE_SCHEMA
OBJECT_CONTRACTS['capture_memory']['properties']['capture_evidence'] = CAPTURE_EVIDENCE_SCHEMA
CLASSIFICATION_RECEIPT_SCHEMA = _strict_object(
    {'status': {'type': 'string', 'enum': ['queued', 'skipped', 'unavailable']},
     'job_id': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'},
     'reason': {'type': 'string', 'maxLength': 100}}, ['status'])
for _triage_save_tool in ('save_memory', 'capture_memory', 'ingest_source', 'append_review',
                         'promote_review_to_memory', 'update_memory', 'undo_memory_operation',
                         'ingest_connector_event', 'replay_connector_event', 'consolidate_memories'):
    OBJECT_CONTRACTS[_triage_save_tool]['properties']['classification'] = CLASSIFICATION_RECEIPT_SCHEMA

def normalize_tool_result(name: str, result: Any) -> dict[str, Any]:
    """Normalize all tool results to the MCP object-root requirement."""

    if name in {"search_wiki", "search_sources"} and isinstance(result, dict):
        return result
    if name in LIST_RESULT_TOOLS:
        return {"items": result}
    if name == "read_page" and not isinstance(result, dict):
        raise TypeError("read_page handler must return a guarded content snapshot")
    if not isinstance(result, dict):
        raise TypeError(f"{name} returned a non-object result")
    if name in {"save_memory", "capture_memory", "update_memory"}:
        return {**result, "effects": note_effects()}
    return result
