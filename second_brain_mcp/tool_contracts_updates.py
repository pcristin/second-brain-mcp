"""Strict structured-output schemas for current-memory tools."""

from __future__ import annotations

from typing import Any
from .judgment_contracts import VERIFICATION_OUTPUT_SCHEMA, extended_verification, array, enum, obj


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _array(items: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": items}


OPERATION_CONFLICT_SCHEMA = _object(
    {"path": {"type": "string"}, "reason": {"type": "string"}},
    ["path", "reason"],
)

OPERATION_RESULT_PROPERTIES = {
    "operation_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,64}$"},
    "outcome": {"type": "string", "enum": ["applied", "already_applied", "conflict"]},
    "changed_paths": _array({"type": "string"}),
    "commit": {"type": ["string", "null"]},
    "conflicts": _array(OPERATION_CONFLICT_SCHEMA),
}
OPERATION_RESULT_REQUIRED = [
    "operation_id",
    "outcome",
    "changed_paths",
    "commit",
    "conflicts",
]

UPDATE_MEMORY_SCHEMA = _object(
    {
        **OPERATION_RESULT_PROPERTIES,
        "path": {"type": "string"},
        "previous_paths": _array({"type": "string"}),
    },
    OPERATION_RESULT_REQUIRED,
)
UNDO_MEMORY_OPERATION_SCHEMA = _object(
    OPERATION_RESULT_PROPERTIES,
    OPERATION_RESULT_REQUIRED,
)

BRIEFING_EVIDENCE_SCHEMA = _object(
    {
        "text": {"type": "string"},
        "citation_ids": _array({"type": "string", "pattern": "^[0-9a-f]{64}$"}),
        "effective_at": {"type": "string"},
        "kind": {
            "type": "string",
            "enum": [
                "change",
                "checklist_action",
                "decision",
                "explicit_commitment",
                "open_question",
                "conflict",
                "review_action",
                "review_question",
                "review_resolution",
                "claim_started",
                "claim_ended",
            ],
        },
    },
    ["text", "citation_ids", "effective_at", "kind"],
)
BRIEFING_CITATION_SCHEMA = _object(
    {
        "id": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "path": {"type": "string"},
        "content_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "line_start": {"type": "integer", "minimum": 1},
        "line_end": {"type": "integer", "minimum": 1},
        "excerpt": {"type": "string"},
    },
    ["id", "path", "content_sha256", "line_start", "line_end", "excerpt"],
)
BRIEFING_CONFLICT_SCHEMA = _object(
    {
        "subject": {"type": "string"},
        "relation": {"type": "string"},
        "scope": {"type": "string"},
        "items": _array(BRIEFING_EVIDENCE_SCHEMA),
    },
    ["subject", "relation", "scope", "items"],
)
BRIEFING_COVERAGE_SCHEMA = _object(
    {
        "documents_scanned": {"type": "integer", "minimum": 0},
        "documents_in_scope": {"type": "integer", "minimum": 0},
        "reviews_scanned": {"type": "integer", "minimum": 0},
        "reviews_in_scope": {"type": "integer", "minimum": 0},
        "reviews_excluded": {"type": "integer", "minimum": 0},
        "review_total": {"type": "integer", "minimum": 0},
        "review_queue_fingerprint": {"type": "string"},
        "truncated": {"type": "boolean"},
        "generation": {"type": "integer", "minimum": 0},
        "retries": {"type": "integer", "minimum": 0},
    },
    [
        "documents_scanned",
        "documents_in_scope",
        "reviews_scanned",
        "reviews_in_scope",
        "reviews_excluded",
        "review_total",
        "review_queue_fingerprint",
        "truncated",
        "generation",
        "retries",
    ],
)
BRIEFING_CANDIDATE_SCHEMA = _object(
    {"path": {"type": "string"}, "title": {"type": "string"}, "scope": {"type": "string"}},
    ["path", "title", "scope"],
)
BRIEFING_OVERVIEW_ITEM_SCHEMA = obj({
    'text': {'type': 'string', 'maxLength': 1200},
    'citation_ids': BRIEFING_EVIDENCE_SCHEMA['properties']['citation_ids'],
    'effective_at': {'type': 'string'},
    'kind': enum('recorded_decision', 'recorded_action', 'historical_record', 'project_record'),
    'path': {'type': 'string'}, 'title': {'type': 'string'}, 'page_type': {'type': 'string'},
    'recorded_at': {'type': 'string'},
    'temporal_state': enum('current_candidate', 'undated', 'past', 'superseded',
                           'archived', 'retracted', 'withdrawn', 'deleted'),
    'verification_state': enum('unchecked'),
})
BRIEFING_OVERVIEW_SCHEMA = obj({
    'status': enum('unverified', 'unavailable'),
    'reason': enum('current_truth_not_verified', 'counterevidence_incomplete',
                   'verification_unavailable', 'verification_unchecked',
                   'verification_disabled', 'verification_pending', 'source_changed'),
    'items': array(BRIEFING_OVERVIEW_ITEM_SCHEMA, 20),
    'source_count': {'type': 'integer', 'minimum': 0},
    'total_candidates': {'type': 'integer', 'minimum': 0},
    'returned': {'type': 'integer', 'minimum': 0, 'maximum': 20},
    'truncated': {'type': 'boolean'},
})
BRIEFING_VERIFICATION_SCHEMA = extended_verification({
    'checked_sections': array(enum('current_decisions','next_actions'),2),
    'withheld_items': array(obj({**BRIEFING_EVIDENCE_SCHEMA['properties'],
                                'section': enum('current_decisions','next_actions'),
                                'verification_claim_index': {'type': 'integer', 'minimum': 0, 'maximum': 5},
                                'withholding_reasons': array({'type': 'string'})},
                               [*BRIEFING_EVIDENCE_SCHEMA['required'], 'section'])),
})
BRIEFING_VERIFICATION_SCHEMA['properties']['verified_as_of'] = {'type': 'string'}
# Briefings count all required counterevidence, including sources beyond the
# bounded verification window. Keep the actual source/claim/examined caps.
BRIEFING_VERIFICATION_SCHEMA['properties']['coverage'] = obj({
    **VERIFICATION_OUTPUT_SCHEMA['properties']['coverage']['properties'],
    'requested_sources': {'type': 'integer', 'minimum': 0},
    'examined_sources': {'type': 'integer', 'minimum': 0},
})
BRIEFING_VERIFICATION_SCHEMA['properties']['progress'] = obj({
    'state': enum('pending', 'retry_wait', 'blocked', 'complete', 'stale'),
    'completed_batches': {'type': 'integer', 'minimum': 0},
    'total_batches': {'type': 'integer', 'minimum': 0},
    'claims': array(obj({'text': {'type': 'string'}, 'reason': {'type': 'string'},
                         'examined_sources': {'type': 'integer', 'minimum': 0},
                         'required_sources': {'type': 'integer', 'minimum': 0}}), 6),
})

PROJECT_BRIEFING_SCHEMA = _object(
    {
        "verification": BRIEFING_VERIFICATION_SCHEMA,
        "evidence_overview": BRIEFING_OVERVIEW_SCHEMA,
        "project": {"type": ["string", "null"]},
        "as_of": {"type": "string"},
        "since": {"type": "string"},
        "comparison_period": {"type": "string", "enum": ["explicit", "unspecified"]},
        "current_decisions": _array(BRIEFING_EVIDENCE_SCHEMA),
        "changes": _array(BRIEFING_EVIDENCE_SCHEMA),
        "open_questions": _array(BRIEFING_EVIDENCE_SCHEMA),
        "next_actions": _array(BRIEFING_EVIDENCE_SCHEMA),
        "conflicts": _array(BRIEFING_CONFLICT_SCHEMA),
        "citations": _array(BRIEFING_CITATION_SCHEMA),
        "coverage": BRIEFING_COVERAGE_SCHEMA,
        "warnings": _array({"type": "string"}),
        "candidates": _array(BRIEFING_CANDIDATE_SCHEMA),
    },
    [
        "project",
        "as_of",
        "since",
        "comparison_period",
        "current_decisions",
        "changes",
        "open_questions",
        "next_actions",
        "conflicts",
        "citations",
        "coverage",
        "warnings",
    ],
)

UPDATE_TOOL_OUTPUT_SCHEMAS = {
    "update_memory": UPDATE_MEMORY_SCHEMA,
    "undo_memory_operation": UNDO_MEMORY_OPERATION_SCHEMA,
    "project_briefing": PROJECT_BRIEFING_SCHEMA,
}
